import unittest

from app.radar_targets import validate_bullish_plan


class BullishTargetPlanTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
