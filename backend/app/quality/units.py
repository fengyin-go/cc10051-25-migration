"""带单位的数值指标（评分 / 重复率等比率型指标）。

设计要点
--------
1. 一切比率值内部都以「单位 + Decimal 数值」显式表达，禁止再从展示字符串猜单位。
2. 支持两种历史/现行单位：
   - ``ratio``   小数比率，区间 [0, 1]，如 ``1.00``、``0.90``
   - ``percent`` 百分数，区间 [0, 100]，带 ``%``，如 ``100.00%``、``88%``
3. 同一真实分数的 ``1.00``（ratio）与 ``100.00%``（percent）规范化后等价。
4. 单位信息随指标一起持久化/传输，比较阈值时按单位各自的口径判断，不做隐式猜测。

该模块只依赖标准库，可被领域服务、迁移器、路由和离线脚本共用。
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any


class Unit(str, Enum):
    """比率型指标的计量单位。"""

    RATIO = "ratio"
    PERCENT = "percent"

    @property
    def symbol(self) -> str:
        return "" if self is Unit.RATIO else "%"

    @property
    def lower_bound(self) -> Decimal:
        return Decimal("0")

    @property
    def upper_bound(self) -> Decimal:
        # ratio ∈ [0,1]，percent ∈ [0,100]，边界随单位走，不做隐式换算猜测。
        return Decimal("1") if self is Unit.RATIO else Decimal("100")


class ScoreParseError(ValueError):
    """旧格式无法识别为带单位数值指标时抛出，原值与原因由调用方留存。"""


@dataclass(frozen=True)
class MetricValue:
    """带单位的数值指标，值不可变。

    ``value`` 始终按自身单位解释：ratio 时是 0~1 的小数，percent 时是 0~100 的百分数。
    """

    value: Decimal
    unit: Unit

    def __post_init__(self) -> None:
        if not isinstance(self.value, Decimal):
            object.__setattr__(self, "value", Decimal(str(self.value)))
        if not isinstance(self.unit, Unit):
            object.__setattr__(self, "unit", Unit(self.unit))

    # ---- 构造 ----

    @classmethod
    def of(cls, value: Decimal | str | int | float, unit: Unit | str) -> "MetricValue":
        unit = unit if isinstance(unit, Unit) else Unit(str(unit))
        try:
            dec = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:  # pragma: no cover - 防御
            raise ScoreParseError(f"数值无法解析: {value!r}") from exc
        if not dec.is_finite():
            raise ScoreParseError(f"数值不是有限数: {value!r}")
        return cls(dec, unit)

    @classmethod
    def parse_legacy(cls, raw: Any) -> "MetricValue":
        """解析存量报告里的小数字符串或百分数字符串。

        规则是显式的、可审计的：
        - 去掉首尾空白；带 ``%`` 后缀 => percent，数值须落在 [0,100]
        - 纯小数 => ratio，数值须落在 [0,1]
        - 其余（空串、含字母、多百分号、越界等）一律抛 :class:`ScoreParseError`，
          由迁移器保留原值与失败原因，绝不静默吞掉。
        """
        if raw is None:
            raise ScoreParseError("评分原值为空")
        text = str(raw).strip()
        if not text:
            raise ScoreParseError("评分原值为空字符串")
        if text.count("%") > 1 or "%" in text.rstrip("%"):
            raise ScoreParseError(f"百分号位置非法: {text!r}")

        if text.endswith("%"):
            unit = Unit.PERCENT
            number_part = text[:-1].strip()
        else:
            unit = Unit.RATIO
            number_part = text

        try:
            dec = Decimal(number_part)
        except InvalidOperation as exc:
            raise ScoreParseError(f"无法识别的数值格式: {text!r}") from exc
        if not dec.is_finite():
            raise ScoreParseError(f"数值不是有限数: {text!r}")

        metric = cls(dec, unit)
        if not metric.in_range():
            raise ScoreParseError(
                f"数值 {text!r} 超出 {unit.value} 单位合法区间 "
                f"[{unit.lower_bound}, {unit.upper_bound}]"
            )
        return metric

    # ---- 比较与换算 ----

    def in_range(self) -> bool:
        return self.unit.lower_bound <= self.value <= self.unit.upper_bound

    def to_unit(self, target: Unit | str) -> "MetricValue":
        """显式换算到目标单位；单位信息不丢失。"""
        target = target if isinstance(target, Unit) else Unit(str(target))
        if target is self.unit:
            return self
        if target is Unit.PERCENT:  # ratio -> percent
            return MetricValue(self.value * Decimal("100"), Unit.PERCENT)
        return MetricValue(self.value / Decimal("100"), Unit.RATIO)  # percent -> ratio

    def canonical(self) -> "MetricValue":
        """规范化为统一口径（ratio），用于等价判断与聚合。"""
        return self.to_unit(Unit.RATIO)

    def equivalent(self, other: "MetricValue") -> bool:
        """1.00(ratio) 与 100.00%(percent) 规范化后相等即等价。"""
        return self.canonical().value == other.canonical().value

    def exceeds(self, threshold: "MetricValue") -> bool:
        """按各自来源的阈值比较：先统一到同一单位再比，不猜单位。

        阈值自带单位（质量评分、重复率各有独立阈值），比较前显式换算。
        """
        return self.canonical().value > threshold.canonical().value

    def below(self, threshold: "MetricValue") -> bool:
        """低于阈值判断（质量评分告警用：分数越低越差）。"""
        return self.canonical().value < threshold.canonical().value

    # ---- 展示 ----

    def format(self, places: int | None = None) -> str:
        """按自身单位渲染展示字符串（ratio 不带符号，percent 带 %）。"""
        value = self.value if places is None else self.value.quantize(
            Decimal(1).scaleb(-places)
        )
        text = format(value, "f")
        return f"{text}{self.unit.symbol}"

    def to_storage(self) -> dict[str, str]:
        """持久化/传输结构：数值与单位成对出现。"""
        return {"value": format(self.value, "f"), "unit": self.unit.value}

    @classmethod
    def from_storage(cls, payload: dict[str, Any]) -> "MetricValue":
        try:
            return cls.of(payload["value"], payload["unit"])
        except (KeyError, TypeError, ScoreParseError) as exc:
            raise ScoreParseError(f"带单位指标存储结构损坏: {payload!r}") from exc

    def __str__(self) -> str:
        return self.format()
