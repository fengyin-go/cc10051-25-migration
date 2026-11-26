"""报告读模型：按部署模式提供 v2 / v1 两套读入口的统一视图。

- v2 模式：返回带单位数值指标 + 原始单位 + 规范化数值，可辨认原单位。
- v1 模式（回滚后）：按原报告编号打开，返回旧展示字段，并显式说明数据能否由旧版使用。
- 原始报告与原始评分列始终保留，回滚不丢数据。
"""
from __future__ import annotations

from typing import Any

from app.quality.corrections import CorrectionLedger, DeploymentMode
from app.quality.migration import (
    LEGACY_SCORE_FIELD,
    MIGRATION_STATUS_FIELD,
    SCORE_UNIT_FIELD,
    SCORE_VALUE_FIELD,
    SOURCE_UNIT_FIELD,
)
from app.quality.units import MetricValue, Unit


class ReportReader:
    def __init__(self, quality_rows: list[dict[str, Any]], ledger: CorrectionLedger) -> None:
        self._rows = quality_rows
        self._ledger = ledger

    def _find(self, report_id: int) -> dict[str, Any] | None:
        return next((r for r in self._rows if int(r.get("id", 0)) == report_id), None)

    def open_report(self, report_id: int) -> dict[str, Any]:
        """按原编号打开报告，视图随当前部署模式切换。"""
        row = self._find(report_id)
        if row is None:
            return {"ok": False, "reason": f"报告 {report_id} 不存在", "report_id": report_id}

        base = {
            "report_id": report_id,
            "报告批次": row.get("报告批次"),
            "实体编码": row.get("实体编码"),
            "检查总数": row.get("检查总数"),
            "命中数": row.get("命中数"),
            "status": row.get("status"),
            "原始报告保留": True,
            "原始评分原值": row.get(LEGACY_SCORE_FIELD),
            "迁移状态": row.get(MIGRATION_STATUS_FIELD),
        }
        current = self._ledger.current_correction(report_id)
        if current is not None:
            base["当前更正序号"] = current["seq"]
            base["当前更正来源"] = current["source"]
            base["当前更正受理模式"] = current["mode_when_received"]

        mode = self._ledger.deployment.mode
        if mode is DeploymentMode.V2_METRIC:
            return self._v2_view(row, base, current)
        return self._v1_view(row, base, current)

    def _v2_view(
        self, row: dict[str, Any], base: dict[str, Any], current: dict[str, Any] | None
    ) -> dict[str, Any]:
        if row.get(SCORE_VALUE_FIELD) is None:
            base.update({"ok": True, "reader": "v2", "metric": None,
                         "note": "报告尚未迁移或无有效评分，保留原始展示字段"})
            return base
        metric = MetricValue.of(row[SCORE_VALUE_FIELD], row[SCORE_UNIT_FIELD])
        source_unit = row.get(SOURCE_UNIT_FIELD)
        base.update({
            "ok": True,
            "reader": "v2",
            # 规范化数值（统一 ratio 口径）与来源单位同时给出，可辨认原单位。
            "normalized_metric": metric.to_storage(),
            "source_unit": source_unit,
            "display_by_source_unit": (
                metric.to_unit(Unit(source_unit)).format(places=2) if source_unit else str(metric)
            ),
            "percent_view": metric.to_unit(Unit.PERCENT).format(places=2),
            "legacy_field_preserved": row.get(LEGACY_SCORE_FIELD),
            "rollback": {
                "can_legacy_app_use": True,
                "detail": "新列与旧展示列双写，回滚后旧版应用按原编号读取旧列即可",
            },
        })
        return base

    def _v1_view(
        self, row: dict[str, Any], base: dict[str, Any], current: dict[str, Any] | None
    ) -> dict[str, Any]:
        # 旧版应用只认展示列；该列在每次迁移/更正时都已按来源单位回写。
        base.update({
            "ok": True,
            "reader": "v1",
            "legacy_score_field": LEGACY_SCORE_FIELD,
            "legacy_score_value": row.get(LEGACY_SCORE_FIELD),
        })
        if row.get(SCORE_VALUE_FIELD) is not None:
            metric = MetricValue.of(row[SCORE_VALUE_FIELD], row[SCORE_UNIT_FIELD])
            base["data_usable_by_legacy"] = True
            base["legacy_usage"] = {
                "usable": True,
                "detail": ("旧版应用读取保留的旧展示列即可，原报告编号与原单位均保留；"
                           "带单位新列对旧版透明，不影响旧版解析"),
                "original_unit": row.get(SOURCE_UNIT_FIELD),
                "normalized_value_ignored_by_legacy": metric.to_storage(),
            }
        else:
            base["data_usable_by_legacy"] = True
            base["legacy_usage"] = {
                "usable": True,
                "detail": "报告从未迁移，旧版应用直接使用原始数据",
                "original_unit": None,
            }
        return base
