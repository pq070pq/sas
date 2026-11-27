import unittest

from app.radar_targets import validate_bullish_plan


class LiveRadarTargetValidationTests(unittest.TestCase):
    def test_wit_stale_close_target_is_rejected_against_live_entry(self):
        # The old daily close (2.165) is not a valid entry when the live quote is 2.22.
        result = validate_bullish_plan(2.22, [2.19], 2.165)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "target_not_above_entry")

    def test_valid_targets_must_be_above_live_entry_and_in_order(self):
        result = validate_bullish_plan(2.22, [2.30, 2.45, 2.60], 2.15)
        self.assertTrue(result["valid"])
        self.assertEqual(result["targets"], [2.30, 2.45, 2.60])

    def test_rejects_descending_or_duplicate_targets(self):
        result = validate_bullish_plan(2.22, [2.40, 2.35], 2.15)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "targets_not_strictly_increasing")

    def test_rejects_stop_at_or_above_live_entry(self):
        result = validate_bullish_plan(2.22, [2.30], 2.22)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "stop_not_below_entry")

    def test_rejects_missing_targets(self):
        result = validate_bullish_plan(2.22, [], 2.15)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "missing_targets")


if __name__ == "__main__":
    unittest.main()
