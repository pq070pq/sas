import unittest

from app.radar_targets import validate_bullish_plan
from app.jobs import _resolve_radar_entry
from app.main import build_report


class BullishTargetPlanTests(unittest.TestCase):
    def test_entry_is_frozen_from_same_quote_when_no_technical_entry_exists(self):
        entry, source = _resolve_radar_entry({}, {"live_price": 1.49}, {"price": 1.53})
        self.assertEqual(entry, 1.53)
        self.assertEqual(source, "live_quote")

    def test_technical_entry_has_priority_over_live_quote(self):
        entry, source = _resolve_radar_entry({"entry": 1.50}, {"price": 1.48}, {"price": 1.53})
        self.assertEqual(entry, 1.50)
        self.assertEqual(source, "technical_entry")

    def test_invalid_entry_candidates_are_skipped(self):
        entry, source = _resolve_radar_entry({"entry": float("nan")}, {"live_price": 1.49}, {"price": 1.53})
        self.assertEqual(entry, 1.53)
        self.assertEqual(source, "live_quote")

    def test_accepts_valid_long_plan(self):
        result = validate_bullish_plan(1.515, [1.520, 1.530, 1.545], 1.500)
        self.assertTrue(result["valid"])
        self.assertEqual(result["targets"], [1.520, 1.530, 1.545])

    def test_rejects_target_below_entry(self):
        result = validate_bullish_plan(1.530, [1.520], 1.515)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "target_not_above_entry")

    def test_rejects_unsorted_or_duplicate_targets_without_reordering(self):
        result = validate_bullish_plan(1.500, [1.530, 1.520], 1.490)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "targets_not_strictly_increasing")

    def test_rejects_stop_at_or_above_entry(self):
        result = validate_bullish_plan(1.530, [1.540], 1.535)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "stop_not_below_entry")

    def test_rejects_non_finite_values(self):
        result = validate_bullish_plan(1.530, [float("nan")], 1.515)
        self.assertFalse(result["valid"])

    def test_report_does_not_publish_target_below_reference_entry(self):
        report = build_report(
            "TRON",
            {"price": 1.53, "change_pct": 18.33},
            {
                "entry": 1.53,
                "exit": 1.515,
                "targets": [1.52],
                "radar_checks": {"target": True, "advanced_confirmation": False},
            },
            {"score": 45},
        )
        self.assertIn("غير مؤكدة", report)
        self.assertNotIn("$1.52", report)

    def test_report_preserves_valid_increasing_target_order(self):
        report = build_report(
            "TEST",
            {"price": 1.50},
            {
                "entry": 1.50,
                "exit": 1.48,
                "targets": [1.52, 1.54],
                "radar_checks": {"target": True, "advanced_confirmation": False},
            },
            {"score": 70},
        )
        self.assertIn("$1.52 | $1.54", report)


if __name__ == "__main__":
    unittest.main()
