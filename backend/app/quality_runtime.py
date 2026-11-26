"""质量迁移运行时：把内存仓库的表装配到迁移子域，并提供场景化引导数据。

仓库仍是唯一的内存数据出口（app.store.store），本模块负责把 quality_result、
stats_overview 等表和迁移审计、更正台账、部署状态、看板聚合器串起来。
"""
from __future__ import annotations

from typing import Any

from app.quality import (
    CorrectionLedger,
    CorrectionSource,
    DeploymentMode,
    DeploymentState,
    MetricValue,
    QualityDashboard,
    ReportReader,
    ScoreMigration,
    Thresholds,
    Unit,
)
from app.store import store

# 迁移子域使用的辅助表名（与 18 个业务模块表并存于同一内存仓库）。
AUDIT_TABLE = "quality_score_migration_audit"
CORRECTION_TABLE = "quality_score_corrections"
DEPLOY_TABLE = "quality_deployment_state"


class QualityMigrationRuntime:
    """进程内单例，懒加载，保证路由、服务、脚本拿到同一份状态。"""

    def __init__(self) -> None:
        self._deployment = DeploymentState()
        self._migration: ScoreMigration | None = None
        self._ledger: CorrectionLedger | None = None
        self._dashboard: QualityDashboard | None = None
        self._reader: ReportReader | None = None
        self._bootstrapped = False

    # ---- 表访问 ----

    @property
    def quality_rows(self) -> list[dict[str, Any]]:
        return store.rows("quality_result")

    @property
    def audit_rows(self) -> list[dict[str, Any]]:
        return store.rows(AUDIT_TABLE)

    @property
    def correction_rows(self) -> list[dict[str, Any]]:
        return store.rows(CORRECTION_TABLE)

    @property
    def snapshot_rows(self) -> list[dict[str, Any]]:
        return store.rows("stats_overview")

    # ---- 子域组件（懒装配，始终引用同一份表）----

    @property
    def deployment(self) -> DeploymentState:
        return self._deployment

    @property
    def migration(self) -> ScoreMigration:
        if self._migration is None:
            self._migration = ScoreMigration(self.quality_rows, self.audit_rows)
        return self._migration

    @property
    def ledger(self) -> CorrectionLedger:
        if self._ledger is None:
            self._ledger = CorrectionLedger(
                self.quality_rows, self.correction_rows, self._deployment
            )
        return self._ledger

    @property
    def dashboard(self) -> QualityDashboard:
        if self._dashboard is None:
            self._dashboard = QualityDashboard(self.snapshot_rows)
        return self._dashboard

    @property
    def reader(self) -> ReportReader:
        if self._reader is None:
            self._reader = ReportReader(self.quality_rows, self.ledger)
        return self._reader

    # ---- 部署切换 / 回滚 ----

    def cutover(self, reason: str = "重新切换到带单位数值指标") -> dict[str, str]:
        return self._deployment.cutover(reason)

    def rollback(self, reason: str = "模拟回滚到旧版运行环境") -> dict[str, str]:
        return self._deployment.rollback(reason)

    def mode(self) -> DeploymentMode:
        return self._deployment.mode

    # ---- 场景引导 ----

    def bootstrap_scenario(self) -> dict[str, Any]:
        """写入题目要求的存量/边界场景数据，幂等。

        - R-090：原报告评分 0.90（小数字符串），切换后收到迟到的 88% 更正；
        - R-100：满分报告，存量 100.00%，验证看板不再把 100% 判越界；
        - R-EQUIV：1.00 与 100.00% 同值等价；
        - R-BAD：不明格式，迁移须保留原值与失败原因。
        """
        if self._bootstrapped:
            return {"bootstrapped": True, "report_ids": self._scenario_ids()}
        existing = {int(r["id"]) for r in self.quality_rows}
        next_id = max(existing, default=0) + 1

        def add(batch: str, entity: str, raw_score: str, total: str, hits: str) -> dict[str, Any]:
            nonlocal next_id
            row = {
                "id": next_id,
                "status": "已生成",
                "pending": False,
                "abnormal": False,
                "报告批次": batch,
                "实体编码": entity,
                "检查总数": total,
                "命中数": hits,
                "评分结果": raw_score,
            }
            self.quality_rows.append(row)
            next_id += 1
            return row

        add("QR-2026-090", "ENT-SCORE-90", "0.90", "100", "10")
        add("QR-2026-100", "ENT-SCORE-100", "100.00%", "100", "0")
        add("QR-2026-EQUIV", "ENT-EQUIV", "1.00", "50", "0")
        add("QR-2026-BAD", "ENT-BAD", "优等(待人工确认)", "20", "2")
        self._bootstrapped = True
        return {"bootstrapped": True, "report_ids": self._scenario_ids()}

    def _scenario_ids(self) -> dict[str, int]:
        mapping = {}
        for row in self.quality_rows:
            batch = str(row.get("报告批次", ""))
            if batch == "QR-2026-090":
                mapping["r090"] = int(row["id"])
            elif batch == "QR-2026-100":
                mapping["r100"] = int(row["id"])
            elif batch == "QR-2026-EQUIV":
                mapping["requiv"] = int(row["id"])
            elif batch == "QR-2026-BAD":
                mapping["rbad"] = int(row["id"])
        return mapping

    def scenario_ids(self) -> dict[str, int]:
        return self._scenario_ids()

    # ---- 重复率（独立来源：dup_detect），绝不取质量评分 ----

    def duplication_rate(self) -> MetricValue:
        rows = store.rows("dup_detect")

        def to_int(raw: Any) -> int:
            try:
                return int(str(raw or "0").strip())
            except ValueError:
                return 0

        if not rows:
            return MetricValue.of("0", Unit.RATIO)
        avg = sum(to_int(r.get("候选组数")) for r in rows) / len(rows)
        # 旧实现这里产出百分数串并塞进重复率；现在显式带单位，且与评分链路分离。
        return MetricValue.of(str(avg), Unit.RATIO)

    def thresholds(self) -> Thresholds:
        return self._dashboard._thresholds if self._dashboard else Thresholds.default()


_runtime: QualityMigrationRuntime | None = None


def get_runtime() -> QualityMigrationRuntime:
    global _runtime
    if _runtime is None:
        _runtime = QualityMigrationRuntime()
    return _runtime


__all__ = [
    "QualityMigrationRuntime",
    "get_runtime",
    "CorrectionSource",
    "MetricValue",
    "Unit",
    "DeploymentMode",
    "AUDIT_TABLE",
    "CORRECTION_TABLE",
    "DEPLOY_TABLE",
]
