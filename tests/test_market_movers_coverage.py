import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app import scanner


class MarketMoversCoverageTests(unittest.TestCase):
    def test_includes_all_us_venues_and_us_scoped_feeds(self):
        async def run():
            with (
                patch("app.scanner._discover_us_exchanges", new=AsyncMock(return_value=[
                    {"symbol": "NAS1", "name": "Nasdaq One", "price": 1.2, "change_pct": 8, "volume": 900_000, "exchange": "NASDAQ"},
                    {"symbol": "NYS1", "name": "NYSE One", "price": 2.2, "change_pct": 5, "volume": 800_000, "exchange": "NYSE"},
                    {"symbol": "AMX1", "name": "AMEX One", "price": 3.2, "change_pct": -4, "volume": 700_000, "exchange": "AMEX"},
                    {"symbol": "HIGH1", "name": "High Priced One", "price": 1250.0, "change_pct": 7, "volume": 300_000, "exchange": "NASDAQ"},
                    {"symbol": "PENNY1", "name": "Penny One", "price": 0.05, "change_pct": 9, "volume": 400_000, "exchange": "NYSE"},
                ])),
                patch("app.scanner._discover_openterminal", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_twelvedata", new=AsyncMock(return_value=[
                    {"symbol": "US1", "name": "US Scoped One", "price": 4.2, "change_pct": 3, "volume": 600_000, "exchange": "US"},
                ])),
                patch("app.scanner._discover_panwatch", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_licensed_market_data", new=AsyncMock(return_value=[])),
                patch("app.scanner._discover_finviz_speculative", new=AsyncMock(return_value=[
                    {"symbol": "FIN1", "company": "Finviz One", "price": 5.2, "change_pct": 12, "volume": 500_000, "exchange": "US"},
                    {"symbol": "BAD1", "name": "Example ETF", "price": 1.5, "change_pct": 10, "volume": 900_000, "exchange": "US"},
                ])),
            ):
                return await scanner.discover_market_movers()

        result = asyncio.run(run())
        symbols = {row["symbol"] for row in result["assets"]}
        self.assertTrue(result["available"])
        self.assertEqual(symbols, {"NAS1", "NYS1", "AMX1", "US1", "FIN1", "HIGH1", "PENNY1"})
        self.assertEqual(result["market_session"], "US")
        self.assertIsNone(result["price_min"])
        self.assertIsNone(result["price_max"])
        self.assertEqual(result["price_scope"], "all_positive_prices")

    def test_movers_sources_use_the_full_movers_price_range(self):
        async def run():
            providers = (
                "_discover_us_exchanges",
                "_discover_openterminal",
                "_discover_twelvedata",
                "_discover_panwatch",
                "_discover_licensed_market_data",
            )
            patches = []
            for name in providers:
                mock = AsyncMock(return_value=[])
                patches.append(patch("app.scanner." + name, new=mock))
            patches.append(patch("app.scanner._discover_finviz_speculative", new=AsyncMock(return_value=[])))
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                await scanner.discover_market_movers()
                for item in patches[:5]:
                    item.new.assert_awaited_once()
                    self.assertEqual(item.new.await_args.args[1:], ())

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
