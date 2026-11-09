import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from app import market


class SessionQuoteFreshnessTests(unittest.TestCase):
    def test_regular_quote_requires_fresh_provider_timestamp(self):
        fresh = datetime.now(timezone.utc).timestamp()
        self.assertTrue(market._quote_is_usable_for_session({
            "price": 1.25, "datetime": fresh, "is_extended_hours": False,
        }, "regular"))
        self.assertFalse(market._quote_is_usable_for_session({
            "price": 1.25, "datetime": None, "is_extended_hours": False,
        }, "regular"))
        self.assertFalse(market._quote_is_usable_for_session({
            "price": 1.25, "datetime": fresh - 1200, "is_extended_hours": False,
        }, "regular"))

    def test_extended_quote_requires_fresh_timestamp_and_explicit_session_flag(self):
        fresh = datetime.now(timezone.utc).timestamp()
        base = {"price": 1.25, "datetime": fresh}
        self.assertFalse(market._quote_is_usable_for_session(
            {**base, "is_extended_hours": False}, "afterhours"
        ))
        self.assertTrue(market._quote_is_usable_for_session(
            {**base, "is_extended_hours": True}, "afterhours"
        ))
        self.assertFalse(market._quote_is_usable_for_session(
            {**base, "is_extended_hours": True, "is_overnight_hours": False}, "night"
        ))
        self.assertTrue(market._quote_is_usable_for_session(
            {**base, "is_extended_hours": True, "is_overnight_hours": True}, "night"
        ))


class SessionQuoteFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_fmp_snapshot_without_timestamp_does_not_block_fresh_finnhub_quote(self):
        fresh = datetime.now(timezone.utc).timestamp()
        with patch("app.market._panwatch_extended_quote", new=AsyncMock(return_value=None)), \
             patch("app.market._fmp_quote", new=AsyncMock(return_value={
                 "symbol": "TEST", "price": 1.20, "source": "FMP",
                 "datetime": None, "is_extended_hours": False,
             })), \
             patch("app.market._finnhub_quote", new=AsyncMock(return_value={
                 "symbol": "TEST", "price": 1.23, "source": "Finnhub",
                 "datetime": fresh, "is_extended_hours": False,
             })) as finnhub:
            result = await market.quote("TEST", session="regular")

        self.assertEqual(result["source"], "Finnhub")
        self.assertEqual(result["price"], 1.23)
        finnhub.assert_awaited_once()

    async def test_extended_session_never_returns_regular_hours_snapshot(self):
        fresh = datetime.now(timezone.utc).timestamp()
        with patch.object(market.settings, "twelve_data_api_key", ""), \
             patch.object(market.settings, "twelve_data_api_keys", ""), \
             patch("app.market._panwatch_extended_quote", new=AsyncMock(return_value=None)), \
             patch("app.market._fmp_quote", new=AsyncMock(return_value={
                 "symbol": "TEST", "price": 1.20, "source": "FMP",
                 "datetime": fresh, "is_extended_hours": False,
             })), \
             patch("app.market._finnhub_quote", new=AsyncMock(return_value={
                 "symbol": "TEST", "price": 1.21, "source": "Finnhub",
                 "datetime": fresh, "is_extended_hours": False,
             })), \
             patch("app.market._stooq_quote", new=AsyncMock(return_value=None)):
            with patch("app.cuspwealth_provider.get_cusp_asset", new=AsyncMock(return_value=None)):
                result = await market.quote("TEST", prefer_extended=True, session="afterhours")

        self.assertEqual(result["source"], "unavailable")
        self.assertIsNone(result["price"])


if __name__ == "__main__":
    unittest.main()
