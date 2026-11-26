"""质量报告领域服务：管理按规则维度生成的主数据质量报告、评分与失败重试。

数据链路位置：质量治理层报告端，负责消费规则命中记录，
把评分结果以「带单位数值指标」推送到治理看板快照。

历史修复
--------
- 评分不再只写百分号字符串：生成报告时同时落带单位指标（ratio）与展示字段。
- 推送看板时不再把质量评分塞进「重复率」列，两类指标各走各的字段与阈值。
- 阈值筛选改为数值比较，满分 1.00 / 100% 不会被字符串比较误判。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.quality import MetricValue, ScoreParseError, Unit
from app.quality.migration import (
    LEGACY_SCORE_FIELD,
    SCORE_UNIT_FIELD,
    SCORE_VALUE_FIELD,
    SOURCE_UNIT_FIELD,
)
from app.services.base import BaseModuleService
from app.store import store


class QualityResultService(BaseModuleService):
    MODULE = "quality_result"
    ENTITY = "质量结果"
    OPERATION_TERM = "校验"
    LIST_FIELDS = ["报告批次", "实体编码", "检查总数", "命中数", "评分结果"]
    REQUIRED_FIELDS = ["报告批次", "实体编码", "检查总数"]
    STATUS_ORDER = ["生成中", "已生成", "生成失败"]
    ACTION_RULES = {"生成报告": "已生成", "重试生成": "生成失败"}
    NEGATIVE_ACTIONS = []

    # ---- 业务扩展：质量报告生成与看板推送 ----

    def generate_report(self, entry_id: int) -> dict[str, Any]:
        """汇总规则命中生成质量报告，输出带单位数值指标。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "生成中":
            return {"ok": False, "message": "报告不在生成中状态"}
        total = int(entry.get("检查总数", "0") or 0)
        hits = int(entry.get("命中数", "0") or 0)
        if hits > total:
            entry["status"] = "生成失败"
            entry["abnormal"] = True
            return {"ok": False, "message": "命中数超过检查总数，数据异常"}

        ratio = 1 - (hits / total if total else 0)
        metric = MetricValue.of(str(ratio), Unit.RATIO)
        # 新列：带单位数值指标（规范化口径 + 来源单位）。
        entry[SCORE_VALUE_FIELD] = format(metric.value, "f")
        entry[SCORE_UNIT_FIELD] = Unit.RATIO.value
        entry[SOURCE_UNIT_FIELD] = Unit.RATIO.value
        # 旧展示列保留百分数渲染，单位不靠猜（单位在新列显式存储）。
        entry[LEGACY_SCORE_FIELD] = metric.to_unit(Unit.PERCENT).format(places=2)
        entry["status"] = "已生成"
        entry["pending"] = False
        return {
            "ok": True,
            "metric": metric.to_storage(),
            "display": entry[LEGACY_SCORE_FIELD],
            "total": total,
            "hits": hits,
        }

    def retry_generate(self, entry_id: int, fix_hint: str) -> dict[str, Any]:
        """失败重试：校验数据修复后重新生成。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "质量结果不存在"}
        if entry.get("status") != "生成失败":
            return {"ok": False, "message": "报告未失败，无需重试"}
        entry["status"] = "生成中"
        entry["pending"] = True
        entry["修复说明"] = fix_hint
        return {"ok": True, "message": "已重入生成队列"}

    def consume_rule_hits(self, entry_id: int) -> list[dict[str, Any]]:
        """读取质量规则库的命中记录，作为报告数据源。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return []
        return [r for r in store.rows("quality_rule")
                if r.get("实体编码") == entry.get("实体编码")
                and int(r.get("今日命中", "0") or 0) > 0]

    def push_stats_overview(self, entry_id: int) -> int:
        """把质量评分推送到治理看板快照（质量评分独立列，不占用重复率）。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "已生成":
            return 0
        stats = store.rows("stats_overview")
        stat_id = max((int(r.get("id", 0)) for r in stats), default=0) + 1

        # 优先读带单位指标；没有则显式解析旧展示字段（一次性，解析结果立即带单位）。
        if entry.get(SCORE_VALUE_FIELD) is not None:
            quality = MetricValue.of(entry[SCORE_VALUE_FIELD],
                                     entry.get(SCORE_UNIT_FIELD, Unit.RATIO.value))
        else:
            quality = MetricValue.parse_legacy(entry.get(LEGACY_SCORE_FIELD, "0%"))

        threshold = MetricValue.of("0.9", Unit.RATIO)
        quality_alert = quality.below(threshold)  # 数值比较，100% 不再误报越界

        stats.append({
            "id": stat_id,
            "统计时间": datetime.now(timezone.utc).isoformat(),
            "实体编码": entry.get("实体编码", ""),
            "金记录数": entry.get("检查总数", "0"),
            # 质量评分独立字段，带单位；重复率字段留空，由重复检测链路另行填充。
            "质量评分值": format(quality.canonical().value, "f"),
            "质量评分单位": Unit.RATIO.value,
            "重复率值": None,
            "重复率单位": None,
            "分发延迟": "0",
            "质量评分告警": quality_alert,
            "重复率越界": False,
            "status": "指标越界" if quality_alert else "正常",
            "pending": quality_alert,
            "abnormal": quality_alert,
        })
        return stat_id

    def export_report_markdown(self, entry_id: int) -> str:
        """导出质量报告为 Markdown 文本。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return ""
        lines = [
            f"# 质量报告 {entry.get('报告批次')}",
            f"- 实体编码: {entry.get('实体编码')}",
            f"- 检查总数: {entry.get('检查总数')}",
            f"- 命中数: {entry.get('命中数')}",
            f"- 评分结果(展示): {entry.get(LEGACY_SCORE_FIELD)}",
            f"- 质量评分(带单位): {entry.get(SCORE_VALUE_FIELD)} {entry.get(SCORE_UNIT_FIELD, '')}",
            f"- 原始单位: {entry.get(SOURCE_UNIT_FIELD) or '-'}",
        ]
        return "\n".join(lines)

    def filter_by_score(self, min_score: float) -> list[dict[str, Any]]:
        """按评分阈值筛选低质量报告，供回捞重算（数值比较，不再解析百分号字符串）。"""
        threshold = MetricValue.of(str(min_score), Unit.RATIO)
        result: list[dict[str, Any]] = []
        for r in store.rows(self.MODULE):
            if r.get("status") != "已生成":
                continue
            try:
                if r.get(SCORE_VALUE_FIELD) is not None:
                    metric = MetricValue.of(r[SCORE_VALUE_FIELD],
                                            r.get(SCORE_UNIT_FIELD, Unit.RATIO.value))
                else:
                    metric = MetricValue.parse_legacy(r.get(LEGACY_SCORE_FIELD, "0%"))
            except ScoreParseError:  # 不明格式跳过，留待迁移失败审计处理
                continue
            if metric.below(threshold):
                result.append(r)
        return result
