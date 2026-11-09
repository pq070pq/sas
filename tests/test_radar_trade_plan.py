import unittest

from app.scanner import _complete_targets_from_classification


class RadarTradePlanTests(unittest.TestCase):
    def test_observed_resistance_and_atr_buffered_stop_are_preferred(self):
        targets, observed, ready = _complete_targets_from_classification(
            {"status": "watch", "targets": [], "exit": 0},
            {
                "next_resistance": 1.24,
                "support": 0.91,
                "atr_pct": 8.0,
                "conditional_plan": {"stop_loss": 0.892, "target_1": 1.20},
            },
            1.00,
        )
        self.assertTrue(observed)
        self.assertTrue(ready)
        self.assertEqual(targets["targets"], [1.24])
        self.assertEqual(targets["target_basis"], "observed_resistance")
        self.assertEqual(targets["stop_basis"], "support_atr_buffer")
        self.assertLess(targets["exit"], 1.00)

    def test_atr_projection_is_explicit_and_not_mislabeled_as_resistance(self):
        targets, observed, ready = _complete_targets_from_classification(
            {"status": "insufficient_data", "targets": [], "exit": None},
            {
                "atr_pct": 5.0,
                "support": None,
                "conditional_plan": {"target_1": 1.075, "target_2": 1.125, "stop_loss": 0.925},
            },
            1.00,
        )
        self.assertFalse(observed)
        self.assertTrue(ready)
        self.assertEqual(targets["targets"], [1.125])
        self.assertEqual(targets["target_basis"], "atr_projection")
        self.assertIn("مشروط", targets["target_warning"])
        self.assertEqual(targets["stop_basis"], "atr_volatility")

    def test_invalid_price_or_missing_atr_and_stop_remains_watch(self):
        targets, observed, ready = _complete_targets_from_classification(
            {"status": "watch", "targets": [], "exit": 0},
            {"conditional_plan": {}},
            1.00,
        )
        self.assertFalse(observed)
        self.assertFalse(ready)
        self.assertEqual(targets["status"], "watch")
        self.assertEqual(targets["targets"], [])

        _, _, zero_price_ready = _complete_targets_from_classification({}, {}, 0)
        self.assertFalse(zero_price_ready)


if __name__ == "__main__":
    unittest.main()
