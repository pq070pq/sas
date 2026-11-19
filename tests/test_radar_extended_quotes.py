import unittest
from datetime import datetime
from unittest.mock import patch

from app.market import _panwatch_extended_quote


class ExtendedQuoteFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_panwatch_daily_kline_route_is_not_used_as_intraday_quote(self):
        now = datetime(2026, 10, 29, 8, 5)
        with patch("app.market.httpx.AsyncClient") as client:
            result = await _panwatch_extended_quote("POM", "premarket", now=now)

        self.assertIsNone(result)
        client.assert_not_called()

    async def test_unsupported_session_does_not_emit_or_fetch_quote(self):
        with patch("app.market.httpx.AsyncClient") as client:
            result = await _panwatch_extended_quote("POM", "holiday")

        self.assertIsNone(result)
        client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
