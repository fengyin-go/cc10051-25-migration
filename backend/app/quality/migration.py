"""存量质量评分迁移器：小数字符串 / 百分数 -> 带单位的数值指标。

职责
----
- 逐条读取旧报告的展示用评分字段，显式解析为 :class:`MetricValue`。
- 同一真实分数的 ``1.00`` 与 ``100.00%`` 规范化后等价（落在同一 canonical 值）。
- 无法识别的格式**不丢数据**：保留原值、记录迁移失败原因，报告仍可按原编号打开。
- 回填幂等：同一报告重复回填只确认一笔原始数据（同一条审计记录 + 计数不重复增长）。
- 全程不改写旧字段，旧版应用回滚后仍读取原列、按原编号打开报告。

迁移器只操作传入的表（仓库注入），不直接 import 全局 store，便于离线脚本与单测复用。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from app.quality.units import MetricValue, ScoreParseError, Unit

# 旧版报告里承载评分的展示用列；迁移期间保持只读，回滚后旧版应用继续使用。
LEGACY_SCORE_FIELD = "评分结果"
# 新版带单位数值指标列（数值与单位成对存储，禁止再从展示字段猜单位）。
SCORE_VALUE_FIELD = "质量评分值"
SCORE_UNIT_FIELD = "质量评分单位"
# 该报告评分最初的来源单位（迁移前是什么单位就记什么），便于按"当时单位"查询。
SOURCE_UNIT_FIELD = "原始评分单位"
MIGRATION_STATUS_FIELD = "迁移状态"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class MigrationAudit:
    """一条报告评分的迁移审计记录。"""

    report_id: int
    raw_value: str
    status: str  # migrated | failed
    source_unit: str | None = None
    canonical_value: str | None = None
    metric_unit: str | None = None
    reason: str | None = None
    attempts: int = 0
    updated_at: str = field(default_factory=_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_id": self.report_id,
            "raw_value": self.raw_value,
            "status": self.status,
            "source_unit": self.source_unit,
            "canonical_value": self.canonical_value,
            "metric_unit": self.metric_unit,
            "reason": self.reason,
            "attempts": self.attempts,
            "updated_at": self.updated_at,
        }


@dataclass
class MigrationSummary:
    migrated: int = 0
    failed: int = 0
    skipped_already: int = 0
    audits: list[MigrationAudit] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "migrated": self.migrated,
            "failed": self.failed,
            "skipped_already": self.skipped_already,
            "audits": [a.to_dict() for a in self.audits],
        }


class ScoreMigration:
    """对质量报告表执行可重入的单位迁移。"""

    def __init__(
        self,
        quality_rows: list[dict[str, Any]],
        audit_rows: list[dict[str, Any]],
        *,
        clock: Callable[[], str] = _now,
    ) -> None:
        self._rows = quality_rows
        self._audits = audit_rows
        self._clock = clock

    # ---- 审计存取 ----

    def _find_audit(self, report_id: int) -> dict[str, Any] | None:
        for audit in self._audits:
            if audit.get("report_id") == report_id:
                return audit
        return None

    def _upsert_audit(self, audit: MigrationAudit) -> dict[str, Any]:
        existing = self._find_audit(audit.report_id)
        payload = audit.to_dict()
        if existing is None:
            self._audits.append(payload)
            return payload
        # 幂等：只确认同一笔原始数据，累计 attempts，不新增审计行。
        existing.update(payload)
        return existing

    # ---- 单条 / 批量迁移 ----

    def migrate_one(self, report_id: int) -> dict[str, Any]:
        row = next((r for r in self._rows if int(r.get("id", 0)) == report_id), None)
        if row is None:
            raise KeyError(f"报告 {report_id} 不存在")
        raw = str(row.get(LEGACY_SCORE_FIELD, "") or "")
        existing = self._find_audit(report_id)
        repeated = existing is not None
        base_attempts = int(existing.get("attempts", 0)) if existing else 0

        try:
            metric = MetricValue.parse_legacy(raw)
        except ScoreParseError as exc:
            audit = MigrationAudit(
                report_id=report_id,
                raw_value=raw,
                status="failed",
                reason=str(exc),
                attempts=base_attempts + 1,
                updated_at=self._clock(),
            )
            saved = self._upsert_audit(audit)
            # 失败也在报告上打标，但保留原值列，不写入半成品指标。
            row[MIGRATION_STATUS_FIELD] = "failed"
            return {"report_id": report_id, "status": "failed", "reason": str(exc),
                    "repeated": repeated, "audit": saved}

        canonical = metric.canonical()
        audit = MigrationAudit(
            report_id=report_id,
            raw_value=raw,
            status="migrated",
            source_unit=metric.unit.value,
            canonical_value=format(canonical.value, "f"),
            metric_unit=Unit.RATIO.value,  # 规范化指标统一以 ratio 落库，原单位另存
            attempts=base_attempts + 1,
            updated_at=self._clock(),
        )
        saved = self._upsert_audit(audit)

        # 新列与旧列并存：旧列保持原样供回滚，新列承载带单位数值指标。
        row[SCORE_VALUE_FIELD] = format(canonical.value, "f")
        row[SCORE_UNIT_FIELD] = Unit.RATIO.value
        row[SOURCE_UNIT_FIELD] = metric.unit.value
        row[MIGRATION_STATUS_FIELD] = "migrated"
        return {"report_id": report_id, "status": "migrated",
                "metric": canonical.to_storage(), "source_unit": metric.unit.value,
                "raw_value": raw, "repeated": repeated, "audit": saved}

    def run(self) -> MigrationSummary:
        summary = MigrationSummary()
        for row in self._rows:
            report_id = int(row.get("id", 0))
            existing = self._find_audit(report_id)
            result = self.migrate_one(report_id)
            audit = MigrationAudit(**{k: v for k, v in result["audit"].items()})
            if result["status"] == "migrated":
                if existing is not None and existing.get("status") == "migrated":
                    summary.skipped_already += 1
                else:
                    summary.migrated += 1
            else:
                summary.failed += 1
            summary.audits.append(audit)
        return summary

    # ---- 查询辅助：迁移/回滚期间按原报告及当时单位查询 ----

    def get_audit(self, report_id: int) -> dict[str, Any] | None:
        return self._find_audit(report_id)
