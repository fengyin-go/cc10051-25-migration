"""质量评分单位迁移子域的单元测试（标准库 unittest，无需额外依赖）。"""
from __future__ import annotations

import unittest
from decimal import Decimal

from app.quality import (
    CorrectionLedger,
    CorrectionSource,
    DeploymentMode,
    DeploymentState,
    MetricValue,
    QualityDashboard,
    ReportReader,
    ScoreMigration,
    ScoreParseError,
    Unit,
)


def make_report(report_id: int, raw_score: str, batch: str = "B") -> dict:
    return {
        "id": report_id,
        "status": "已生成",
        "pending": False,
        "abnormal": False,
        "报告批次": batch,
        "实体编码": f"E{report_id}",
        "检查总数": "100",
        "命中数": "0",
        "评分结果": raw_score,
    }


class TestMetricValue(unittest.TestCase):
    def test_parse_legacy_decimal_and_percent(self) -> None:
        ratio = MetricValue.parse_legacy("0.90")
        percent = MetricValue.parse_legacy("90.00%")
        self.assertEqual(ratio.unit, Unit.RATIO)
        self.assertEqual(percent.unit, Unit.PERCENT)
        self.assertTrue(ratio.equivalent(percent))

    def test_full_score_equivalence(self) -> None:
        one = MetricValue.parse_legacy("1.00")
        hundred = MetricValue.parse_legacy("100.00%")
        self.assertTrue(one.equivalent(hundred))
        self.assertEqual(one.canonical().value, Decimal("1"))
        self.assertEqual(hundred.canonical().value, Decimal("1"))

    def test_explicit_conversion_roundtrip(self) -> None:
        metric = MetricValue.of("88", Unit.PERCENT)
        self.assertEqual(metric.to_unit(Unit.RATIO).value, Decimal("0.88"))
        self.assertEqual(
            metric.to_unit(Unit.RATIO).to_unit(Unit.PERCENT).value, Decimal("88")
        )

    def test_unknown_formats_raise_and_keep_message(self) -> None:
        for bad in ("", "优等", "1.2.3", "10%%", "1.5", "120%", "abc%"):
            with self.subTest(bad=bad):
                with self.assertRaises(ScoreParseError):
                    MetricValue.parse_legacy(bad)

    def test_numeric_threshold_not_string_comparison(self) -> None:
        # 旧字符串比较会让 "100.00" < "90" 为真；数值比较下满分不告警。
        full = MetricValue.of("100", Unit.PERCENT)
        threshold = MetricValue.of("0.9", Unit.RATIO)
        self.assertFalse(full.below(threshold))
        low = MetricValue.of("88", Unit.PERCENT)
        self.assertTrue(low.below(threshold))

    def test_storage_roundtrip(self) -> None:
        metric = MetricValue.of("0.88", Unit.RATIO)
        again = MetricValue.from_storage(metric.to_storage())
        self.assertEqual(again, metric)


class TestMigration(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            make_report(1, "0.90"),
            make_report(2, "100.00%"),
            make_report(3, "优等(待人工确认)"),
        ]
        self.audits: list[dict] = []
        self.migration = ScoreMigration(self.rows, self.audits)

    def test_migrate_mixed_formats(self) -> None:
        summary = self.migration.run()
        self.assertEqual(summary.migrated, 2)
        self.assertEqual(summary.failed, 1)
        self.assertEqual(self.rows[0]["质量评分值"], "0.90")
        self.assertEqual(self.rows[0]["原始评分单位"], "ratio")
        # 100.00% 规范化为 ratio=1（Decimal 保留除式精度写作 1.00，数值即 1）。
        self.assertEqual(Decimal(self.rows[1]["质量评分值"]), Decimal("1"))
        self.assertEqual(self.rows[1]["质量评分单位"], "ratio")
        self.assertEqual(self.rows[1]["原始评分单位"], "percent")

    def test_failed_keeps_raw_and_reason(self) -> None:
        self.migration.run()
        audit = self.migration.get_audit(3)
        self.assertEqual(audit["status"], "failed")
        self.assertEqual(audit["raw_value"], "优等(待人工确认)")
        self.assertIn("无法识别", audit["reason"])
        # 原始展示列保持不动，报告仍可按原编号打开。
        self.assertEqual(self.rows[2]["评分结果"], "优等(待人工确认)")
        self.assertNotIn("质量评分值", self.rows[2])

    def test_idempotent_backfill_single_audit(self) -> None:
        first = self.migration.migrate_one(1)
        second = self.migration.migrate_one(1)
        self.assertFalse(first["repeated"])
        self.assertTrue(second["repeated"])
        self.assertEqual(sum(1 for a in self.audits if a["report_id"] == 1), 1)
        self.assertEqual(self.audits[0]["attempts"], 2)

    def test_full_run_twice_is_idempotent(self) -> None:
        self.migration.run()
        summary = self.migration.run()
        self.assertEqual(summary.skipped_already, 2)
        self.assertEqual(len(self.audits), 3)


class TestCorrectionsAndRollback(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [make_report(1, "0.90")]
        self.corrections: list[dict] = []
        self.deployment = DeploymentState()
        self.ledger = CorrectionLedger(self.rows, self.corrections, self.deployment)
        self.reader = ReportReader(self.rows, self.ledger)

    def test_v2_then_legacy_corrections_chain(self) -> None:
        r1 = self.ledger.apply_correction(
            1, value="88", unit=Unit.PERCENT, source=CorrectionSource.V2_APP)
        r2 = self.ledger.apply_correction(
            1, raw="88%", source=CorrectionSource.LEGACY_ENTRY)
        self.assertTrue(r1["ok"] and r2["ok"])
        self.assertEqual(r2["correction_seq"], 2)
        self.assertEqual(r2["supersedes_seq"], 1)
        self.assertEqual(r2["interpreted_metric"]["unit"], "percent")
        self.assertEqual(r2["normalized_metric"]["value"], "0.88")
        self.assertTrue(r2["replayable_after_rollback"])
        # 双写：旧列按来源单位渲染，新列规范化 ratio。
        self.assertEqual(self.rows[0]["评分结果"], "88.00%")
        self.assertEqual(self.rows[0]["质量评分值"], "0.88")

    def test_legacy_entry_rejects_unknown_format(self) -> None:
        result = self.ledger.apply_correction(
            1, raw="良好", source=CorrectionSource.LEGACY_ENTRY)
        self.assertFalse(result["accepted"])
        self.assertIn("reason", result)
        self.assertEqual(len(self.corrections), 0)

    def test_as_of_unit_equivalent(self) -> None:
        self.ledger.apply_correction(1, value="88", unit=Unit.PERCENT)
        self.assertEqual(
            self.ledger.as_of_unit(1, Unit.RATIO).value, Decimal("0.88"))
        self.assertEqual(
            self.ledger.as_of_unit(1, Unit.PERCENT).value, Decimal("88"))

    def test_rollback_reader_view_and_legacy_usability(self) -> None:
        self.ledger.apply_correction(1, value="88", unit=Unit.PERCENT)
        v2 = self.reader.open_report(1)
        self.assertEqual(v2["reader"], "v2")
        self.assertEqual(v2["normalized_metric"]["value"], "0.88")
        self.assertEqual(v2["source_unit"], "percent")

        self.deployment.rollback()
        v1 = self.reader.open_report(1)
        self.assertEqual(v1["reader"], "v1")
        self.assertEqual(v1["legacy_score_value"], "88.00%")
        self.assertTrue(v1["data_usable_by_legacy"])
        self.assertTrue(v1["原始报告保留"])

    def test_rollback_keeps_original_report_id(self) -> None:
        self.deployment.rollback()
        view = self.reader.open_report(1)
        self.assertEqual(view["report_id"], 1)
        self.assertEqual(view["原始评分原值"], "0.90")


class TestDashboard(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshots: list[dict] = []
        self.dashboard = QualityDashboard(self.snapshots)

    def test_full_score_not_out_of_bound(self) -> None:
        snap = self.dashboard.refresh_snapshot(
            entity_code="E1",
            quality_score=MetricValue.of("100", Unit.PERCENT),
            duplication_rate=MetricValue.of("0.01", Unit.RATIO),
        )
        self.assertEqual(snap["status"], "正常")
        self.assertFalse(snap["质量评分告警"])
        found = self.dashboard.boundary_lookup(MetricValue.of("100", Unit.PERCENT))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["status"], "正常")

    def test_low_score_alarms_but_dup_independent(self) -> None:
        snap = self.dashboard.refresh_snapshot(
            entity_code="E2",
            quality_score=MetricValue.of("0.88", Unit.RATIO),
            duplication_rate=MetricValue.of("0.01", Unit.RATIO),
        )
        self.assertTrue(snap["质量评分告警"])
        self.assertFalse(snap["重复率越界"])

    def test_dup_breach_uses_own_threshold(self) -> None:
        snap = self.dashboard.refresh_snapshot(
            entity_code="E3",
            quality_score=MetricValue.of("0.99", Unit.RATIO),
            duplication_rate=MetricValue.of("0.2", Unit.RATIO),
        )
        self.assertFalse(snap["质量评分告警"])
        self.assertTrue(snap["重复率越界"])

    def test_legacy_chart_carries_units(self) -> None:
        self.dashboard.refresh_snapshot(
            entity_code="E4",
            quality_score=MetricValue.of("1", Unit.RATIO),
            duplication_rate=MetricValue.of("0", Unit.RATIO),
        )
        series = self.dashboard.legacy_series("E4")
        self.assertEqual(series[0]["评分结果"], "100.00%")
        self.assertEqual(series[0]["_units"]["质量评分"], "ratio")


if __name__ == "__main__":
    unittest.main(verbosity=2)
