import asyncio
import inspect
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

from app import scanner


class RadarPriceRangeTests(unittest.TestCase):
    def test_unified_radar_has_no_default_price_bounds(self):
        for price in (0.01, 0.05, 6.01, 15.00, 1250.00):
            with self.subTest(price=price):
                self.assertTrue(scanner._price_matches_bounds(price))
        self.assertFalse(scanner._price_matches_bounds(0))
        self.assertFalse(scanner._price_matches_bounds(-1))

    def test_optional_bounds_remain_available_for_specialized_callers(self):
        self.assertFalse(scanner._price_matches_bounds(0.29, 0.30, 6.00))
        self.assertTrue(scanner._price_matches_bounds(0.30, 0.30, 6.00))
        self.assertTrue(scanner._price_matches_bounds(6.00, 0.30, 6.00))
        self.assertFalse(scanner._price_matches_bounds(6.01, 0.30, 6.00))

    def test_momentum_classification_accepts_low_and_high_price_stocks(self):
        for price in (0.05, 6.01, 1250.00):
            with self.subTest(price=price):
                row = {"price": price, "change_pct": 10.1, "volume": 500_001, "market_cap": 0}
                self.assertEqual(scanner._classify_momentum_candidate(row), "small")

    def test_daily_filter_attempts_all_positive_price_equities(self):
        candidates = [
            {"symbol": "PENNY", "price": 0.05, "change_pct": 30, "volume": 5_000_000},
            {"symbol": "MID", "price": 25.00, "change_pct": 30, "volume": 5_000_000},
            {"symbol": "HIGH", "price": 1250.00, "change_pct": 30, "volume": 5_000_000},
            {"symbol": "INVALID", "price": 0, "change_pct": 30, "volume": 5_000_000},
            {"symbol": "ETF", "price": 25.00, "change_pct": 30, "volume": 5_000_000, "name": "Example ETF"},
        ]
        async def fake_candles(client, symbol, **kwargs):
            return [], "fixture"
        with (
            patch("app.scanner._momentum_time_filter",
                  return_value=({"small": 1.0, "large": 1.0}, datetime(2026, 10, 29))),
            patch("app.scanner._get_analysis_candles", new=AsyncMock(side_effect=fake_candles)) as candles,
        ):
            result, diagnostics = asyncio.run(scanner._apply_daily_momentum_filter(candidates))
        self.assertEqual(result, [])
        called = {call.args[1] for call in candles.await_args_list}
        self.assertEqual(called, {"PENNY", "MID", "HIGH"})

    def test_main_discovery_provider_adapters_default_to_unbounded_price(self):
        for name in (
            "_discover_licensed_market_data", "_discover_us_exchanges",
            "_discover_openterminal", "_discover_twelvedata", "_discover_panwatch",
            "discover_low_price_stocks",
        ):
            with self.subTest(provider=name):
                signature = inspect.signature(getattr(scanner, name))
                self.assertIsNone(signature.parameters["price_min"].default)
                self.assertIsNone(signature.parameters["price_max"].default)

    def test_gap_watch_helper_is_kept_for_legacy_data_compatibility(self):
        row = {
            "price": 8.34, "previous_close": 5.97, "change_pct": 39.7,
            "volume": 17_100_000, "quote_type": "EQUITY", "exchange": "NASDAQ",
        }
        self.assertTrue(scanner._is_gap_watch_candidate(row))


if __name__ == "__main__":
    unittest.main()
