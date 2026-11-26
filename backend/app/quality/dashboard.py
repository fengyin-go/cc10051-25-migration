"""治理看板指标聚合：质量评分与重复率分离，各自独立来源、独立阈值。

修复的历史缺陷
--------------
1. 旧实现把质量评分写进 ``重复率`` 列，两类指标混用。这里两条链路彻底分开：
   - 质量评分：来源是质量报告（quality_result）的带单位数值指标；
   - 重复率：来源是重复检测器（dup_detect）的候选组统计，绝不取质量评分。
2. 旧实现用字符串比较（``"100.00" < "90"`` 为真）导致满分误报越界。
   这里全部比较都走 :class:`MetricValue` 的数值比较，100% 是合法上边界，不再越界。
3. 趋势与告警只读带单位数值指标，不从展示字段猜单位。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from app.quality.units import MetricValue, Unit


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Thresholds:
    """两类指标各自独立的比较阈值（各自携带单位）。"""

    # 质量评分：低于该值触发评分告警（分数越低越差）。
    min_quality_score: MetricValue
    # 重复率：高于该值触发重复率越界（比率越高越差）。
    max_duplication_rate: MetricValue

    @classmethod
    def default(cls) -> "Thresholds":
        return cls(
            min_quality_score=MetricValue.of("0.9", Unit.RATIO),
            max_duplication_rate=MetricValue.of("0.05", Unit.RATIO),
        )


class QualityDashboard:
    """基于带单位数值指标刷新看板趋势与告警。"""

    def __init__(
        self,
        snapshot_rows: list[dict[str, Any]],
        *,
        thresholds: Thresholds | None = None,
        clock: Callable[[], str] = _now,
    ) -> None:
        self._snapshots = snapshot_rows
        self._thresholds = thresholds or Thresholds.default()
        self._clock = clock

    # ---- 快照刷新 ----

    def refresh_snapshot(
        self,
        *,
        entity_code: str,
        quality_score: MetricValue,
        duplication_rate: MetricValue,
        golden_count: int = 0,
    ) -> dict[str, Any]:
        """写入一条新快照。两类指标分字段、各自带单位，绝不互相占用。"""
        if not quality_score.in_range() or not duplication_rate.in_range():
            raise ValueError("指标超出自身单位合法区间")

        snapshot_id = max((int(s.get("id", 0)) for s in self._snapshots), default=0) + 1
        snapshot = {
            "id": snapshot_id,
            "统计时间": self._clock(),
            "实体编码": entity_code,
            "金记录数": str(golden_count),
            # 质量评分独立列：带单位数值指标。
            "质量评分值": format(quality_score.canonical().value, "f"),
            "质量评分单位": Unit.RATIO.value,
            # 重复率独立列：来源是重复检测器，与质量评分互不污染。
            "重复率值": format(duplication_rate.canonical().value, "f"),
            "重复率单位": Unit.RATIO.value,
            "分发延迟": "0",
        }
        alerts = self._evaluate(quality_score, duplication_rate)
        # 任一指标告警即越界；满分（100%）在上边界内，不会被误判。
        snapshot["质量评分告警"] = alerts["quality_alert"]
        snapshot["重复率越界"] = alerts["duplication_alert"]
        snapshot["alerts"] = alerts
        snapshot["status"] = "指标越界" if alerts["has_alert"] else "正常"
        snapshot["pending"] = alerts["has_alert"]
        snapshot["abnormal"] = alerts["has_alert"]
        self._snapshots.append(snapshot)
        return snapshot

    def _evaluate(
        self, quality_score: MetricValue, duplication_rate: MetricValue
    ) -> dict[str, Any]:
        quality_alert = quality_score.below(self._thresholds.min_quality_score)
        duplication_alert = duplication_rate.exceeds(self._thresholds.max_duplication_rate)
        return {
            "has_alert": bool(quality_alert or duplication_alert),
            "quality_alert": bool(quality_alert),
            "duplication_alert": bool(duplication_alert),
            "quality_score": quality_score.to_storage(),
            "duplication_rate": duplication_rate.to_storage(),
            "thresholds": {
                "min_quality_score": self._thresholds.min_quality_score.to_storage(),
                "max_duplication_rate": self._thresholds.max_duplication_rate.to_storage(),
            },
        }

    def set_thresholds(self, thresholds: Thresholds) -> None:
        self._thresholds = thresholds

    # ---- 趋势 / 边界查询 ----

    def trend(self, entity_code: str) -> list[dict[str, Any]]:
        """按实体输出时序，指标均为带单位数值，供看板绘制趋势。"""
        series = []
        for s in self._snapshots:
            if s.get("实体编码") != entity_code:
                continue
            series.append({
                "统计时间": s.get("统计时间", ""),
                "质量评分": {"value": s.get("质量评分值"), "unit": s.get("质量评分单位")},
                "重复率": {"value": s.get("重复率值"), "unit": s.get("重复率单位")},
                "status": s.get("status"),
            })
        return series

    def boundary_lookup(self, target: MetricValue) -> list[dict[str, Any]]:
        """按数值指标查边界，例如按 100%（ratio=1）查看满分报告是否被判越界。"""
        target_canonical = target.canonical().value
        found = []
        for s in self._snapshots:
            raw = s.get("质量评分值")
            if raw is None:
                continue
            metric = MetricValue.of(raw, s.get("质量评分单位", Unit.RATIO.value))
            if metric.canonical().value == target_canonical:
                found.append({
                    "id": s.get("id"),
                    "实体编码": s.get("实体编码"),
                    "统计时间": s.get("统计时间"),
                    "质量评分": metric.to_storage(),
                    "质量评分展示": metric.to_unit(target.unit).format(places=2),
                    "质量评分告警": s.get("质量评分告警"),
                    "重复率越界": s.get("重复率越界"),
                    "status": s.get("status"),
                })
        return found

    def legacy_series(self, entity_code: str) -> list[dict[str, Any]]:
        """旧图表读入口：把带单位指标渲染成旧展示字符串，但单位仍随数据可查。

        旧图表只认字符串列；这里集中做一次显式换算，避免旧代码各处自行猜单位。
        """
        out = []
        for point in self.trend(entity_code):
            quality = MetricValue.from_storage(point["质量评分"])
            dup = MetricValue.from_storage(point["重复率"])
            out.append({
                "统计时间": point["统计时间"],
                # 旧图表字段名保持不变，值按百分数渲染以贴合旧看板习惯。
                "评分结果": quality.to_unit(Unit.PERCENT).format(places=2),
                "重复率": dup.to_unit(Unit.PERCENT).format(places=2),
                # 同时回带单位，旧入口回执可说明数据口径。
                "_units": {"质量评分": quality.unit.value, "重复率": dup.unit.value},
            })
        return out
