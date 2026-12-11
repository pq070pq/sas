import time
import unittest
from unittest.mock import AsyncMock, patch

from app import scanner
from app.scanner import _complete_targets_from_classification


class RadarTradePlanTests(unittest.IsolatedAsyncioTestCase):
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

    def test_conditional_targets_never_reverse_when_resistance_exceeds_atr_projection(self):
        target1, target2 = scanner._ordered_conditional_targets(
            price=1.00, atr=0.10, next_resistance=1.50,
        )
        self.assertEqual(target1, 1.50)
        self.assertIsNone(target2)

    def test_conditional_targets_keep_atr_projection_above_first_resistance(self):
        target1, target2 = scanner._ordered_conditional_targets(
            price=1.00, atr=0.30, next_resistance=1.20,
        )
        self.assertEqual(target1, 1.20)
        self.assertEqual(target2, 1.75)
        self.assertGreater(target2, target1)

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

    async def test_unavailable_benchmark_is_cached_to_avoid_repeated_provider_timeouts(self):
        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        with patch.object(scanner, "_benchmark_cache") as cache, \
             patch.object(scanner.httpx, "AsyncClient", FakeClient), \
             patch.object(scanner, "_get_analysis_candles", new_callable=AsyncMock) as fetch:
            cache.get.side_effect = [
                None,
                (time.monotonic(), {"candles": [], "unavailable": True}),
            ]
            fetch.return_value = ([], "unavailable")
            first = await scanner._benchmark_return("QQQ", 20)
            second = await scanner._benchmark_return("QQQ", 20)

        self.assertEqual(first, (None, None))
        self.assertEqual(second, (None, None))
        fetch.assert_awaited_once()
        cache.put.assert_called_once_with("QQQ", {"candles": [], "unavailable": True})


if __name__ == "__main__":
    unittest.main()
