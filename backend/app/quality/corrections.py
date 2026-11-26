"""评分更正台账与部署切换（v2 带单位指标 / v1 旧版回滚）。

关键约束
--------
- 更正一律带显式单位进入台账，报告更正到来时不需要从展示用字段猜单位。
- 台账只追加、不改写历史；每次更正递增序号，记录被它取代的上一笔。
- 新旧两套读入口共用同一台账：新版按带单位数值指标受理，旧读入口仍受理旧字符串，
  但受理瞬间即显式解析并在回执里写明归一化结果，标明回滚后可否被旧版使用。
- 部署模式（v2_metric / v1_legacy）可切换并留痕；回滚只是切换读入口，
  旧列与新列始终双写，原始报告编号与原单位都保留。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

from app.quality.migration import (
    LEGACY_SCORE_FIELD,
    SCORE_UNIT_FIELD,
    SCORE_VALUE_FIELD,
    SOURCE_UNIT_FIELD,
)
from app.quality.units import MetricValue, ScoreParseError, Unit


class DeploymentMode(str, Enum):
    V2_METRIC = "v2_metric"   # 新版：带单位数值指标
    V1_LEGACY = "v1_legacy"   # 旧版：小数字符串 / 百分数字符串


class CorrectionSource(str, Enum):
    V2_APP = "v2_metric_api"       # 新版应用显式带单位提交
    LEGACY_ENTRY = "legacy_read_entry"  # 尚未下线的旧读入口，提交旧字符串


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DeploymentState:
    """部署模式状态机：切换与模拟回滚都留痕，台账可审计。"""

    mode: DeploymentMode = DeploymentMode.V2_METRIC
    history: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.history.append({"at": _now(), "mode": self.mode.value, "reason": "初始模式"})

    def transition(self, mode: DeploymentMode | str, reason: str) -> dict[str, str]:
        mode = mode if isinstance(mode, DeploymentMode) else DeploymentMode(str(mode))
        event = {"at": _now(), "mode": mode.value, "reason": reason}
        self.mode = mode
        self.history.append(event)
        return event

    def rollback(self, reason: str = "模拟回滚到旧版运行环境") -> dict[str, str]:
        return self.transition(DeploymentMode.V1_LEGACY, reason)

    def cutover(self, reason: str = "重新切换到带单位数值指标") -> dict[str, str]:
        return self.transition(DeploymentMode.V2_METRIC, reason)


class CorrectionLedger:
    """评分更正台账（append-only）+ 报告双写。"""

    def __init__(
        self,
        quality_rows: list[dict[str, Any]],
        correction_rows: list[dict[str, Any]],
        deployment: DeploymentState,
        *,
        clock: Callable[[], str] = _now,
    ) -> None:
        self._rows = quality_rows
        self._corrections = correction_rows
        self._deployment = deployment
        self._clock = clock

    # ---- 基础读取 ----

    @property
    def deployment(self) -> DeploymentState:
        return self._deployment

    def _find_report(self, report_id: int) -> dict[str, Any]:
        row = next((r for r in self._rows if int(r.get("id", 0)) == report_id), None)
        if row is None:
            raise KeyError(f"报告 {report_id} 不存在")
        return row

    def history_of(self, report_id: int) -> list[dict[str, Any]]:
        return [c for c in self._corrections if int(c["report_id"]) == report_id]

    def current_correction(self, report_id: int) -> dict[str, Any] | None:
        history = self.history_of(report_id)
        return history[-1] if history else None

    def as_of_unit(self, report_id: int, unit: Unit | str) -> MetricValue | None:
        """按原报告 + 指定单位查询当前评分（迁移/回滚期间的"当时单位"查询）。"""
        unit = unit if isinstance(unit, Unit) else Unit(str(unit))
        current = self.current_correction(report_id)
        if current is None:
            return None
        metric = MetricValue.from_storage(current["metric"])
        return metric.to_unit(unit)

    # ---- 受理更正 ----

    def apply_correction(
        self,
        report_id: int,
        *,
        value: Any = None,
        unit: Unit | str | None = None,
        raw: str | None = None,
        source: CorrectionSource | str = CorrectionSource.V2_APP,
    ) -> dict[str, Any]:
        """受理一笔评分更正并双写报告。

        两种入口：
        - 新版应用：``value`` + ``unit`` 显式给出带单位数值；
        - 旧读入口：只给 ``raw`` 旧字符串，受理瞬间显式解析，失败则拒绝并回传原因。
        """
        source = source if isinstance(source, CorrectionSource) else CorrectionSource(str(source))
        report = self._find_report(report_id)
        received_at = self._clock()

        if source is CorrectionSource.LEGACY_ENTRY:
            if raw is None:
                raise ValueError("旧读入口必须提交原始字符串 raw")
            try:
                metric = MetricValue.parse_legacy(raw)
            except ScoreParseError as exc:
                return {"ok": False, "report_id": report_id, "reason": str(exc),
                        "raw_payload": raw, "accepted": False}
            raw_payload = str(raw)
        else:
            if unit is None:
                raise ValueError("新版应用更正必须显式携带 unit")
            metric = MetricValue.of(value, unit)
            if not metric.in_range():
                return {"ok": False, "report_id": report_id,
                        "reason": f"数值超出 {metric.unit.value} 单位合法区间",
                        "accepted": False}
            raw_payload = metric.format(places=2)

        history = self.history_of(report_id)
        seq = len(history) + 1
        previous_seq = seq - 1
        canonical = metric.canonical()

        correction = {
            "correction_id": f"CR-{report_id:04d}-{seq:02d}",
            "report_id": report_id,
            "seq": seq,
            "supersedes_seq": previous_seq if previous_seq else None,
            "source": source.value,
            "mode_when_received": self._deployment.mode.value,
            "source_unit": metric.unit.value,
            "raw_payload": raw_payload,
            "metric": metric.to_storage(),
            "canonical": canonical.to_storage(),
            "received_at": received_at,
        }
        self._corrections.append(correction)
        self._write_through(report, metric, received_at, seq)

        receipt = self._build_receipt(report_id, correction, metric, source)
        correction["receipt"] = receipt
        return receipt

    def _write_through(
        self, report: dict[str, Any], metric: MetricValue, at: str, seq: int
    ) -> None:
        """新列 + 旧列双写：新列承载带单位指标，旧列供回滚后的旧版应用读取。"""
        canonical = metric.canonical()
        report[SCORE_VALUE_FIELD] = format(canonical.value, "f")
        report[SCORE_UNIT_FIELD] = Unit.RATIO.value
        report[SOURCE_UNIT_FIELD] = metric.unit.value
        # 旧展示列按本次更正的来源单位渲染；单位在新列与台账中显式保存，不靠猜。
        report[LEGACY_SCORE_FIELD] = metric.format(places=2)
        report["最新更正序号"] = seq
        report["最新更正时间"] = at

    def _build_receipt(
        self,
        report_id: int,
        correction: dict[str, Any],
        metric: MetricValue,
        source: CorrectionSource,
    ) -> dict[str, Any]:
        canonical = metric.canonical()
        is_legacy = source is CorrectionSource.LEGACY_ENTRY
        return {
            "ok": True,
            "accepted": True,
            "receipt_no": f"RCV-{report_id:04d}-{correction['seq']:02d}",
            "report_id": report_id,
            "correction_id": correction["correction_id"],
            "correction_seq": correction["seq"],
            "supersedes_seq": correction["supersedes_seq"],
            "accepted_by": source.value,
            "mode_when_received": self._deployment.mode.value,
            "received_at": correction["received_at"],
            "raw_payload": correction["raw_payload"],
            # 受理瞬间即显式解析，回执直接带回单位与归一化值。
            "interpreted_metric": metric.to_storage(),
            "source_unit": metric.unit.value,
            "normalized_metric": canonical.to_storage(),
            "legacy_field_written": metric.format(places=2),
            # 旧读入口的回执必须说明：该笔数据回滚后能否被旧版使用。
            "replayable_after_rollback": True,
            "legacy_compatible": is_legacy or self._deployment.mode is DeploymentMode.V1_LEGACY,
            "current": True,
        }
