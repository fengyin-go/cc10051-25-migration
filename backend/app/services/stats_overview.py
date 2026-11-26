"""治理看板数据领域服务：管理主数据治理核心指标的时序快照、越界判定与重算。

数据链路位置：治理指标层汇总端，负责消费发布/检测/分发各环节数据。

历史修复
--------
- 质量评分与重复率彻底分离：重复率只来自重复检测器（dup_detect），
  绝不读取质量报告评分；两者各有独立字段、独立来源、独立阈值。
- 全部比率以带单位数值指标承载，比较走数值口径，
  消除 ``"100.00" < "90"`` 这类字符串比较导致的满分误报。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.quality import MetricValue, Thresholds, Unit
from app.services.base import BaseModuleService
from app.store import store


class StatsOverviewService(BaseModuleService):
    MODULE = "stats_overview"
    ENTITY = "统计快照"
    OPERATION_TERM = "计算"
    LIST_FIELDS = ["统计时间", "实体编码", "金记录数", "重复率", "分发延迟"]
    REQUIRED_FIELDS = ["统计时间", "实体编码", "金记录数"]
    STATUS_ORDER = ["正常", "指标越界", "数据缺失"]
    ACTION_RULES = {"重算快照": "指标越界", "忽略告警": "数据缺失"}
    NEGATIVE_ACTIONS = ["忽略告警"]

    def __init__(self) -> None:
        self.thresholds = Thresholds.default()

    # ---- 业务扩展：指标汇总与越界判定 ----

    def recompute_snapshot(self, entry_id: int) -> dict[str, Any]:
        """重算快照：重复率仅从重复检测器聚合，与质量评分无关。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "统计快照不存在"}
        golden_rows = [p for p in store.rows("golden_publish") if p.get("status") == "已发布"]

        def _to_int(raw: Any) -> int:
            try:
                return int(str(raw or "0").strip())
            except ValueError:
                return 0

        golden_count = sum(_to_int(p.get("金记录数")) for p in golden_rows)
        dup_rows = store.rows("dup_detect")
        dup_ratio = (sum(_to_int(d.get("候选组数")) for d in dup_rows)
                     / max(len(dup_rows), 1))
        dup_metric = MetricValue.of(str(dup_ratio), Unit.RATIO)

        entry["金记录数"] = str(golden_count)
        # 重复率独立列，带单位，不再塞百分号字符串。
        entry["重复率值"] = format(dup_metric.value, "f")
        entry["重复率单位"] = Unit.RATIO.value
        entry["重复率"] = dup_metric.to_unit(Unit.PERCENT).format(places=2)  # 兼容旧展示列
        entry["统计时间"] = datetime.now(timezone.utc).isoformat()
        entry["status"] = "正常"
        entry["重复率越界"] = False
        return {"ok": True, "golden_count": golden_count,
                "duplication_rate": dup_metric.to_storage()}

    def check_thresholds(self, entry_id: int, max_dup_rate: float) -> dict[str, Any]:
        """按重复率阈值判定越界（数值比较）；质量评分不在此方法职责内。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "统计快照不存在"}

        if entry.get("重复率值") is not None:
            dup_metric = MetricValue.of(entry["重复率值"],
                                        entry.get("重复率单位", Unit.RATIO.value))
        else:
            # 旧数据兜底：显式解析展示列后立即规范化到 ratio，
            # 不做 >1 猜测，也不把 percent 口径直接与 ratio 阈值比较。
            try:
                dup_metric = MetricValue.parse_legacy(entry.get("重复率", "0%")).canonical()
            except ValueError:
                dup_metric = MetricValue.of("0", Unit.RATIO)

        threshold = MetricValue.of(str(max_dup_rate), Unit.RATIO)
        breach = dup_metric.exceeds(threshold)
        if breach:
            entry["status"] = "指标越界"
            entry["pending"] = True
            entry["abnormal"] = True
            entry["重复率越界"] = True
        else:
            entry["status"] = "正常"
            entry["重复率越界"] = False
        return {"ok": True, "breach": breach,
                "duplication_rate": dup_metric.to_storage(),
                "threshold": threshold.to_storage()}

    def check_quality_alert(self, entry_id: int) -> dict[str, Any]:
        """质量评分告警：独立来源（质量报告新列）+ 独立阈值，与重复率互不影响。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "统计快照不存在"}
        if entry.get("质量评分值") is None:
            return {"ok": False, "message": "该快照没有质量评分来源数据"}
        quality = MetricValue.of(entry["质量评分值"],
                                  entry.get("质量评分单位", Unit.RATIO.value))
        alert = quality.below(self.thresholds.min_quality_score)
        entry["质量评分告警"] = alert
        if alert:
            entry["status"] = "指标越界"
            entry["pending"] = True
            entry["abnormal"] = True
        return {"ok": True, "quality_alert": alert,
                "quality_score": quality.to_storage(),
                "threshold": self.thresholds.min_quality_score.to_storage()}

    def consume_publish_stats(self, entry_id: int) -> dict[str, Any]:
        """读取发布模块的金记录产量。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {}
        rows = [p for p in store.rows("golden_publish") if p.get("status") == "已发布"]
        return {"published": len(rows),
                "golden_total": sum(int(p.get("金记录数", "0") or 0) for p in rows)}

    def consume_dist_latency(self, entry_id: int) -> dict[str, Any]:
        """读取分发模块的积压量估算分发延迟。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {}
        rows = store.rows("dist_task")
        backlog = sum(1 for t in rows if t.get("status") in ("排队中", "分发中"))
        failed = sum(1 for t in rows if t.get("status") == "分发失败")
        latency = backlog * 10 + failed * 30
        entry["分发延迟"] = str(latency)
        return {"backlog": backlog, "failed": failed, "latency_minutes": latency}

    def ignore_alert(self, entry_id: int, reason: str) -> str:
        """忽略越界告警并记录忽略原因。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return "统计快照不存在"
        entry["status"] = "数据缺失"
        entry["忽略原因"] = reason
        entry["pending"] = False
        return f"告警已忽略: {reason}"

    def export_trend_series(self, entity_code: str) -> list[dict[str, Any]]:
        """导出某实体的指标时序序列（带单位数值），供看板绘制。"""
        series = []
        for r in store.rows(self.MODULE):
            if r.get("实体编码") != entity_code:
                continue
            series.append({
                "统计时间": r.get("统计时间", ""),
                "金记录数": r.get("金记录数", "0"),
                "质量评分": {"value": r.get("质量评分值"),
                             "unit": r.get("质量评分单位")},
                "重复率": {"value": r.get("重复率值"),
                           "unit": r.get("重复率单位")},
            })
        return series
