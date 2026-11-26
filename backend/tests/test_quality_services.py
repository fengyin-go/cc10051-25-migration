"""领域服务回归：满分不越界、质量评分与重复率分离、阈值数值比较。"""
from __future__ import annotations

import unittest

from app.quality import MetricValue, Unit
from app.services import service_for
from app.store import store


class TestQualityResultService(unittest.TestCase):
    def setUp(self) -> None:
        # 每个用例使用独立的报告行，避免与其他测试的内存数据互相干扰。
        self.service = service_for("quality_result")
        entry, _ = self.service.create_entry({
            "报告批次": "QR-UT-FULL", "实体编码": "ENT-UT-FULL",
            "检查总数": "100", "命中数": "0", "评分结果": "",
        })
        self.entry_id = entry["id"]
        entry["status"] = "生成中"

    def test_full_score_generates_metric_and_no_alert(self) -> None:
        result = self.service.generate_report(self.entry_id)
        self.assertTrue(result["ok"])
        self.assertEqual(result["metric"], {"value": "1.0", "unit": "ratio"})
        snap_id = self.service.push_stats_overview(self.entry_id)
        snap = store.find("stats_overview", snap_id)
        self.assertEqual(snap["status"], "正常")
        self.assertFalse(snap["质量评分告警"])
        # 关键回归：质量评分不得占用重复率列。
        self.assertIsNone(snap["重复率值"])
        self.assertIsNone(snap["重复率单位"])

    def test_string_compare_bug_eliminated(self) -> None:
        # 旧实现的字符串比较会把满分判越界；现在全部走数值比较。
        self.assertTrue("100.00" < "90")  # 证明旧字符串比较确实误判
        full = MetricValue.of("100", Unit.PERCENT)
        self.assertFalse(full.below(MetricValue.of("0.9", Unit.RATIO)))


class TestStatsOverviewService(unittest.TestCase):
    def setUp(self) -> None:
        self.service = service_for("stats_overview")
        rows = store.rows("stats_overview")
        self.snap_id = max((int(r["id"]) for r in rows), default=0) + 1
        rows.append({
            "id": self.snap_id, "统计时间": "2026-11-26", "实体编码": "ENT-UT",
            "金记录数": "10",
            "质量评分值": "0.8", "质量评分单位": "ratio",
            "重复率值": "0.01", "重复率单位": "ratio",
            "分发延迟": "0", "status": "正常",
        })

    def test_two_metrics_have_independent_thresholds(self) -> None:
        dup = self.service.check_thresholds(self.snap_id, 0.05)
        self.assertFalse(dup["breach"])  # 重复率 1% 未超 5%
        self.assertEqual(dup["duplication_rate"]["unit"], "ratio")
        quality = self.service.check_quality_alert(self.snap_id)
        self.assertTrue(quality["quality_alert"])  # 评分 0.8 低于 0.9
        self.assertEqual(quality["quality_score"]["value"], "0.8")

    def test_legacy_percent_display_normalized_before_compare(self) -> None:
        snap = store.find("stats_overview", self.snap_id)
        snap["重复率值"] = None
        snap["重复率单位"] = None
        snap["重复率"] = "50.00%"  # 旧展示列，percent 口径
        result = self.service.check_thresholds(self.snap_id, 0.6)
        # 50% 规范化为 0.5，不超过 0.6，证明没有按 >1 猜单位。
        self.assertFalse(result["breach"])
        self.assertEqual(result["duplication_rate"]["unit"], "ratio")
        self.assertEqual(result["duplication_rate"]["value"], "0.50")


if __name__ == "__main__":
    unittest.main(verbosity=2)
