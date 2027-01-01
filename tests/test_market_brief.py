import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app import market_brief


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, *args):
        result = MagicMock()
        result.scalars.return_value.first.return_value = None
        return result

    def add(self, *args):
        pass

    async def commit(self):
        pass


class OpeningReportDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_is_sent_with_vix_and_survives_a_failed_source(self):
        async def macro(symbol):
            if symbol == "XAU/USD":
                raise RuntimeError("source down")
            return {"price": {"VIX": 17.69}.get(symbol, 7265.61), "change_pct": -0.9, "datetime": "2026-12-31"}

        send = AsyncMock()
        settings = MagicMock(market_brief_enabled=True, telegram_channel_id="1", telegram_bot_token="t",
                             market_brief_window_minutes=65, finnhub_api_key="")
        status = {"session": "premarket", "minutes_to_open": 60, "date": "2027-01-04"}
        with patch.multiple(market_brief, settings=settings, market_status=lambda: status, SessionLocal=_Session,
                            macro_quote=macro, send_message=send, select=MagicMock(), ScheduledReport=MagicMock(),
                            _general_news=AsyncMock(return_value=[]), _economic_events=AsyncMock(return_value=[])), \
                patch.object(market_brief.httpx, "AsyncClient", MagicMock(return_value=_Session())):
            result = await market_brief.publish_market_brief()
        self.assertTrue(result["sent"])
        text = send.call_args.args[1]
        self.assertIn("VIX:</b> 17.69", text)
        self.assertNotIn("الذهب:", text)
        self.assertIn("بعد 60 دقيقة", text)


if __name__ == "__main__":
    unittest.main()
