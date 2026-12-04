import asyncio
import unittest
from unittest.mock import AsyncMock
from datetime import datetime
from unittest.mock import patch

from app import scanner


class RadarPriceRangeTests(unittest.TestCase):
    def test_configured_range_matches_user_requirement(self):
        self.assertEqual(scanner.MIN_PRICE, 0.30)
        self.assertEqual(scanner.MAX_PRICE, 6.00)

    def test_lower_and_upper_boundaries_are_included(self):
        for price in (0.30, 6.00):
            with self.subTest(price=price):
                row = {"price": price, "change_pct": 10.1, "volume": 500_001, "market_cap": 0}
                self.assertEqual(scanner._classify_momentum_candidate(row), "small")

    def test_prices_outside_range_do_not_pass_small_stock_gate(self):
        for price in (0.29, 6.01):
            with self.subTest(price=price):
                row = {"price": price, "change_pct": 10.1, "volume": 500_001, "market_cap": 0}
                self.assertIsNone(scanner._classify_momentum_candidate(row))

    def test_gap_watch_accepts_stock_that_gapped_from_in_range_previous_close(self):
        row = {
            "price": 8.34,
            "previous_close": 5.97,
            "change_pct": 39.7,
            "volume": 17_100_000,
            "quote_type": "EQUITY",
            "exchange": "NASDAQ",
        }
        self.assertTrue(scanner._is_gap_watch_candidate(row))

    def test_gap_watch_rejects_stock_without_in_range_previous_close(self):
        row = {
            "price": 8.34,
            "previous_close": 7.20,
            "change_pct": 39.7,
            "volume": 17_100_000,
            "quote_type": "EQUITY",
            "exchange": "NASDAQ",
        }
        self.assertFalse(scanner._is_gap_watch_candidate(row))

    def test_gap_watch_accepts_large_breakout_without_arbitrary_price_ceiling(self):
        row = {
            "price": 14.00,
            "previous_close": 1.84,
            "change_pct": 660.9,
            "volume": 17_100_000,
            "quote_type": "EQUITY",
            "exchange": "NASDAQ",
        }
        self.assertTrue(scanner._is_gap_watch_candidate(row))

    def test_gap_watch_derives_previous_close_from_observed_percent_change(self):
        row = {
            "price": 14.00,
            "change_pct": 660.9,
            "volume": 17_100_000,
            "quote_type": "EQUITY",
            "exchange": "NASDAQ",
        }
        self.assertTrue(scanner._is_gap_watch_candidate(row))

    def test_gap_watch_rejects_low_volume_or_out_of_range_previous_close(self):
        base = {
            "price": 8.34,
            "previous_close": 5.97,
            "change_pct": 39.7,
            "volume": 17_100_000,
            "quote_type": "EQUITY",
            "exchange": "NASDAQ",
        }
        self.assertFalse(scanner._is_gap_watch_candidate({**base, "volume": 10_000}))
        self.assertFalse(scanner._is_gap_watch_candidate({**base, "previous_close": 7.20}))

    def test_discovery_keeps_a_verified_breakout_above_six_dollars(self):
        candles = [
            {"open": 13.8, "high": 14.2, "low": 13.7, "close": 14.0, "volume": 100_000}
            for _ in range(29)
        ]
        candles.append(
            {"open": 13.9, "high": 14.5, "low": 13.8, "close": 14.2, "volume": 500_000}
        )
        async def run():
            with (
                patch("app.scanner._discover_us_exchanges", new=AsyncMock(return_value=[{
                    "symbol": "JEM", "name": "JEM", "price": 14.2,
                    "previous_close": 1.84, "change_pct": 671.7,
                    "volume": 17_100_000, "exchange": "NASDAQ",
                }])),
                patch("app.scanner._discover_openterminal", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_twelvedata", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_panwatch", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_licensed_market_data", new=AsyncMock(return_value=[])),
                patch("app.scanner.discover_tradingview_mcp", new=AsyncMock(return_value=[])),
                patch("app.scanner._get_analysis_candles", new=AsyncMock(return_value=(candles, "test"))),
            ):
                return await scanner.discover_low_price_stocks()

        candidates = asyncio.run(run())
        jem = next((row for row in candidates if row.get("symbol") == "JEM"), None)
        self.assertIsNotNone(jem)
        self.assertEqual(jem["price"], 14.2)
        self.assertTrue(jem["gap_watch_only"])
        self.assertEqual(jem["momentum_section"], "gap_watch")
        self.assertEqual(jem["opportunity_status"], "watch")

    def test_discovery_early_mover_uses_live_volume_without_aborting_scan(self):
        candles = [
            {"open": 1.00, "high": 1.03, "low": 0.99, "close": 1.01, "volume": 100_000}
            for _ in range(29)
        ]
        candles.append(
            {"open": 1.01, "high": 1.08, "low": 1.00, "close": 1.07, "volume": 105_000}
        )

        async def run():
            with (
                patch("app.scanner._discover_us_exchanges", new=AsyncMock(return_value=[{
                    "symbol": "EARLY", "name": "Early Mover", "price": 1.07,
                    "change_pct": 6.0, "volume": 300_000, "exchange": "NASDAQ",
                }])),
                patch("app.scanner._discover_openterminal", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_twelvedata", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_panwatch", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_licensed_market_data", new=AsyncMock(return_value=[])),
                patch("app.scanner.discover_tradingview_mcp", new=AsyncMock(return_value=[])),
                patch("app.scanner._get_analysis_candles", new=AsyncMock(return_value=(candles, "test"))),
            ):
                return await scanner.discover_low_price_stocks()

        candidates = asyncio.run(run())
        early = next((row for row in candidates if row.get("symbol") == "EARLY"), None)
        self.assertIsNotNone(early)
        self.assertEqual(early["momentum_section"], "early_mover")
        self.assertTrue(early["movement_signal"])

    def test_daily_momentum_filter_drops_out_of_range_rows_before_ohlcv(self):
        candidates = [
            {"symbol": "ABOVE", "price": 6.01, "previous_close": 6.10, "change_pct": 30, "volume": 5_000_000},
            {"symbol": "BELOW", "price": 0.29, "change_pct": 30, "volume": 5_000_000},
        ]
        with patch(
            "app.scanner._momentum_time_filter",
            return_value=({"small": 1.0, "large": 1.0}, datetime(2026, 10, 29)),
        ):
            result, diagnostics = asyncio.run(scanner._apply_daily_momentum_filter(candidates))

        self.assertEqual(result, [])
        self.assertEqual(diagnostics["status"], "no_candidates_in_price_range")


if __name__ == "__main__":
    unittest.main()
