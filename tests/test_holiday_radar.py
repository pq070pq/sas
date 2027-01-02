import re
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

from app import holiday_radar, market
from app.market_calendar import next_regular_open

NY = ZoneInfo("America/New_York")
QUOTES = {
    "SPX": {"price": 7265.61, "change_pct": -0.9, "datetime": "2026-12-31"},
    "IXIC": {"price": 24493.17, "change_pct": -0.96, "datetime": "2026-12-31"},
    "DJI": {"price": 49962.51, "change_pct": -0.98, "datetime": "2026-12-30"},
    "VIX": {"price": 17.69, "change_pct": 5.17, "datetime": "2026-12-31"},
    "XAU/USD": {"price": 3577.63, "change_pct": None},
    "BTC/USD": {"price": 48930, "change_pct": "-0.8"},
}


class HolidayRadarTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stored, self.send = {}, AsyncMock()

        async def last_sent(key):
            return self.stored.get(key)

        async def mark_sent(now, *keys):
            self.stored.update({key: now for key in keys})

        async def macro(symbol):
            return QUOTES[symbol]

        async def xaus(symbol):
            return {"WTI": {"price": 80.87, "change_pct": 5.9, "datetime": "2026-12-31"},
                    "DXY": {"price": 104.0, "change_pct": 0.1, "datetime": "2026-10-30"}}[symbol]

        completed = lambda now=None: date(2026, 12, 31)
        settings = Mock(telegram_channel_id="1", telegram_bot_token="t")
        for target, values in (
            (holiday_radar, dict(last_sent=last_sent, mark_sent=mark_sent, send_message=self.send, settings=settings, macro_quote=macro,
                                 _xaus_index_quote=xaus, _btc_6h_change=AsyncMock(return_value=-3.2), _last_completed_session=completed,
                                 market_status=lambda: {"holiday": False, "session": "weekend"},
                                 next_regular_open=lambda: datetime(2027, 1, 4, 9, 30, tzinfo=NY))),
            (market, dict(_last_completed_session=completed)),
        ):
            patcher = patch.multiple(target, **values)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_report_has_every_indicator_and_only_current_values(self):
        self.assertTrue((await holiday_radar.publish_holiday_radar())["sent"])
        raw = self.send.call_args.args[1]
        text = re.sub("[\u200f\u2066-\u2069]", "", raw)
        for part in ("S&amp;P 500</b>  <code>7,265.61</code>  ▼ 0.90%", "ناسداك", "إغلاق الخميس 31 ديسمبر", "😐 <b>VIX</b>  <code>17.69</code>  ▲ 5.17%",
                     "▰▰▰▰▱▱▱▱▱▱", "قلق معتاد", "<code>$3,577.63</code>", "النفط WTI", "<code>$48,930.00</code>  ▼ 0.80%",
                     "آخر 6 ساعات: ▼ 3.20% ⚡ حركة قوية", "الاثنين 4 يناير، 5:30 م", "نهاية الأسبوع"):
            self.assertIn(part, text)
        self.assertIn("إغلاق الأربعاء 30 ديسمبر", text)
        self.assertNotIn("مؤشر الدولار", text)  # two months old
        self.assertLess(len(text), 4000)

    async def test_restart_does_not_repeat_messages(self):
        await holiday_radar.publish_holiday_radar()
        self.assertEqual((await holiday_radar.publish_holiday_radar())["reason"], "interval_not_reached")
        self.assertEqual((await holiday_radar.publish_btc_holiday_update())["reason"], "interval_not_reached")
        self.assertEqual(self.send.await_count, 1)
        self.stored = {key: value - timedelta(hours=3, minutes=1) for key, value in self.stored.items()}
        self.assertTrue((await holiday_radar.publish_btc_holiday_update())["sent"])
        self.assertFalse((await holiday_radar.publish_holiday_radar())["sent"])

    async def test_failed_send_is_retried(self):
        self.send.side_effect = RuntimeError
        self.assertFalse((await holiday_radar.publish_holiday_radar())["sent"])
        self.assertEqual(self.stored, {})

    async def test_nothing_is_sent_without_prices_or_in_a_session(self):
        with patch.object(holiday_radar, "macro_quote", AsyncMock(side_effect=RuntimeError)), \
                patch.object(holiday_radar, "_xaus_index_quote", AsyncMock(return_value=None)):
            self.assertEqual((await holiday_radar.publish_holiday_radar())["reason"], "no_real_prices")
        with patch.object(holiday_radar, "market_status", lambda: {"holiday": False, "session": "regular"}):
            self.assertFalse((await holiday_radar.publish_holiday_radar())["sent"])
        self.send.assert_not_awaited()

    def test_next_opening_skips_weekends_and_holidays(self):
        self.assertEqual(next_regular_open(datetime(2027, 1, 1, 12, tzinfo=NY)), datetime(2027, 1, 4, 9, 30, tzinfo=NY))
        self.assertEqual(next_regular_open(datetime(2027, 1, 16, 12, tzinfo=NY)), datetime(2027, 1, 19, 9, 30, tzinfo=NY))


if __name__ == "__main__":
    unittest.main()
