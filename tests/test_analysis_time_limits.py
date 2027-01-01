import inspect
import re
import unittest
from unittest.mock import AsyncMock, patch

from app import main


class AnalysisTimeLimitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        main._SESSION_QUOTE_CACHE.clear()
        main._SESSION_QUOTE_LOCKS.clear()

    async def _calls(self, session):
        empty = AsyncMock(return_value={"symbol": "TEST", "price": None})
        with patch.object(main, "market_status", return_value={"session": session}), \
             patch.object(main, "quote", empty), patch.object(main.asyncio, "sleep", AsyncMock()):
            await main._quote_for_current_session("TEST")
        return empty.await_count

    async def test_closed_market_does_not_repeat_the_provider_chain(self):
        self.assertEqual(await self._calls("holiday"), 1)
        self.assertEqual(await self._calls("weekend"), 1)

    async def test_live_session_still_retries(self):
        self.assertEqual(await self._calls("regular"), 2)

    def test_external_stages_are_bounded(self):
        source = inspect.getsource(main.stock_analyze)
        for stage in ("shared_technical_targets(symbol)", "_quote_for_current_session(symbol), timeout",
                      "company_news(", "company_fundamentals(", "tipranks_analysis(", "translate_stock_news("):
            self.assertIn(f"asyncio.wait_for({stage}", source)
        self.assertRegex(source, r"classify_sas\(symbol, q, allow_twelve_fallback=True\), timeout=20\.0")
        self.assertTrue(re.search(r"ai_result = await ai_task", source))


if __name__ == "__main__":
    unittest.main()
