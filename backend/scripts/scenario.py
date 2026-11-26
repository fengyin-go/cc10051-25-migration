#!/usr/bin/env python3
"""端到端演练：质量评分单位迁移 + 部署切换/回滚 + 看板边界。

直接用领域运行时跑通题目要求的完整故事，打印每一步的关键证据：
  1. 存量小数/百分数/不明格式迁移（含 1.00 与 100.00% 等价、失败留痕、幂等回填）
  2. 切换后迟到的 88% 更正、旧读入口受理回执
  3. 切换态与模拟回滚态分别查询当前评分与旧图表
  4. 满分 100% 边界不再越界
  5. 打开两份报告辨认原单位与规范化数值
  6. 回切原运行环境后报告详情说明旧版可用性、保留原报告

用法：python3 scripts/scenario.py
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.quality import (  # noqa: E402
    CorrectionSource,
    MetricValue,
    Unit,
)
from app.quality_runtime import get_runtime  # noqa: E402


def show(title: str, payload: object) -> None:
    print("\n" + "=" * 78)
    print(f"▶ {title}")
    print("-" * 78)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def main() -> None:
    rt = get_runtime()
    boot = rt.bootstrap_scenario()
    ids = boot["report_ids"]
    r090, r100, requiv, rbad = ids["r090"], ids["r100"], ids["requiv"], ids["rbad"]
    show("0. 引导存量数据（小数 0.90 / 百分数 100.00% / 小数 1.00 / 不明格式）",
         {"ids": ids, "mode": rt.mode().value})

    # ---- 1. 存量迁移 ----
    summary = rt.migration.run()
    show("1a. 全量迁移审计（migrated / failed，失败保留原值与原因）", summary.to_dict())

    equiv = rt.reader.open_report(requiv)
    show("1b. 等价性：旧 1.00 与 100.00% 规范化后等价（ratio=1）",
         {"report": equiv["报告批次"], "normalized_metric": equiv["normalized_metric"],
          "percent_view": equiv["percent_view"], "source_unit": equiv["source_unit"]})

    bad = rt.migration.get_audit(rbad)
    show("1c. 不明格式：保留原值与迁移失败原因，报告仍可按原编号打开",
         {"audit": bad, "open_report": rt.reader.open_report(rbad)})

    # 幂等：重复回填只确认同一笔原数据
    again = rt.migration.migrate_one(r090)
    audit_after = rt.migration.get_audit(r090)
    show("1d. 重复回填幂等：审计仍是同一笔，attempts 累加，不新增行",
         {"repeated": again["repeated"], "audit_attempts": audit_after["attempts"],
          "audit_count_for_report":
              sum(1 for a in rt.audit_rows if a["report_id"] == r090)})

    # ---- 2. 看板刷新 + 满分边界 ----
    score90 = MetricValue.of("0.9", Unit.RATIO)
    score100 = MetricValue.of("100", Unit.PERCENT)
    dup = rt.duplication_rate()
    rt.dashboard.refresh_snapshot(entity_code="ENT-SCORE-90", quality_score=score90,
                                  duplication_rate=dup, golden_count=100)
    rt.dashboard.refresh_snapshot(entity_code="ENT-SCORE-100", quality_score=score100,
                                  duplication_rate=dup, golden_count=100)
    show("2a. 看板按带单位数值指标刷新（质量评分与重复率独立列、独立阈值）",
         rt.dashboard.trend("ENT-SCORE-100"))

    boundary = rt.dashboard.boundary_lookup(MetricValue.of("100", Unit.PERCENT))
    show("2b. 按 100% 查边界：满分报告 status=正常、质量评分告警=False（不再越界）",
         boundary)

    # ---- 3. 切换后迟到的 88% 更正（新版带单位 + 旧读入口并存）----
    receipt_v2 = rt.ledger.apply_correction(
        r090, value="88", unit=Unit.PERCENT, source=CorrectionSource.V2_APP)
    show("3a. 切换态收到迟到 88% 更正（新版应用，显式带单位）回执", receipt_v2)

    receipt_legacy = rt.ledger.apply_correction(
        r090, raw="88%", source=CorrectionSource.LEGACY_ENTRY)
    show("3b. 旧读入口也受理 88%：受理即显式解析，回执说明回滚后旧版可用",
         receipt_legacy)

    history = rt.ledger.history_of(r090)
    show("3c. 更正台账（append-only，标注每次取代关系与受理模式）",
         [{"seq": c["seq"], "supersedes": c["supersedes_seq"],
           "source": c["source"], "mode": c["mode_when_received"],
           "source_unit": c["source_unit"], "canonical": c["canonical"]}
          for c in history])

    # 更正落地后刷新看板快照，使趋势/旧图表引用最新一次更正（88%），而非旧的 90%。
    latest = MetricValue.from_storage(rt.ledger.current_correction(r090)["metric"])
    rt.dashboard.refresh_snapshot(entity_code="ENT-SCORE-90", quality_score=latest,
                                  duplication_rate=dup, golden_count=100)

    # ---- 4. 切换态查询：当前评分 + 旧图表 ----
    cur_v2 = rt.reader.open_report(r090)
    legacy_chart_v2 = rt.dashboard.legacy_series("ENT-SCORE-90")
    show("4. 切换态（v2）查询该报告当前评分与旧图表",
         {"mode": rt.mode().value, "report": cur_v2, "legacy_chart": legacy_chart_v2})

    # 按当时单位查询（percent 与 ratio 两种口径）
    show("4b. 按原报告 + 当时单位查询（88% 与 0.88 等价）",
         {"percent": rt.ledger.as_of_unit(r090, Unit.PERCENT).to_storage(),
          "ratio": rt.ledger.as_of_unit(r090, Unit.RATIO).to_storage()})

    # ---- 5. 模拟回滚 ----
    rollback_event = rt.rollback()
    cur_v1 = rt.reader.open_report(r090)
    legacy_chart_v1 = rt.dashboard.legacy_series("ENT-SCORE-90")
    show("5. 模拟回滚到旧版运行环境：按原编号打开 + 旧图表 + 旧版可用性说明",
         {"event": rollback_event, "mode": rt.mode().value,
          "report": cur_v1, "legacy_chart": legacy_chart_v1})

    # 回滚期间旧读入口再受理一笔，回执标明 replayable_after_rollback
    receipt_in_legacy = rt.ledger.apply_correction(
        r090, raw="87%", source=CorrectionSource.LEGACY_ENTRY)
    show("5b. 回滚态旧读入口受理回执（legacy_compatible=True，可由旧版使用）",
         {"receipt_no": receipt_in_legacy["receipt_no"],
          "interpreted_metric": receipt_in_legacy["interpreted_metric"],
          "legacy_field_written": receipt_in_legacy["legacy_field_written"],
          "replayable_after_rollback": receipt_in_legacy["replayable_after_rollback"],
          "legacy_compatible": receipt_in_legacy["legacy_compatible"]})

    # ---- 6. 重新切回新版 ----
    cutover_event = rt.cutover()
    show("6. 重新切换到带单位数值指标后查询当前评分（引用最新一笔更正）",
         {"event": cutover_event, "mode": rt.mode().value,
          "report": rt.reader.open_report(r090),
          "current_correction": rt.ledger.current_correction(r090)["correction_id"]})

    # ---- 7. 打开两份报告辨认原单位与规范化数值 ----
    show("7. 打开两份报告（0.90 报告与满分报告）：原单位 + 规范化数值",
         {"r090": rt.reader.open_report(r090), "r100": rt.reader.open_report(r100)})

    # ---- 8. 回切原运行环境后的旧版可用性结论 ----
    rt.rollback("部署后回切原运行环境")
    final90 = rt.reader.open_report(r090)
    final100 = rt.reader.open_report(r100)
    show("8. 回切原运行环境：详情说明数据能否由旧版使用，且保留原报告",
         {"mode": rt.mode().value,
          "r090_legacy_usage": final90["legacy_usage"],
          "r100_legacy_usage": final100["legacy_usage"],
          "原始报告保留_r090": final90["原始报告保留"],
          "原始评分原值_r100": final100["原始评分原值"]})

    print("\n✅ 场景演练完成")


if __name__ == "__main__":
    main()
