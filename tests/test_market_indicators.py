import unittest
from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from app import market

NY = ZoneInfo("America/New_York")
HOLIDAY = datetime(2027, 1, 1, 17, 50, tzinfo=NY)
STAMP = lambda *a: datetime(*a, tzinfo=NY).timestamp()


class IndicatorDateTests(unittest.TestCase):
    def test_last_completed_session_skips_holiday_weekend_and_open_session(self):
        done = market._last_completed_session
        self.assertEqual(done(HOLIDAY), date(2026, 12, 31))
        self.assertEqual(done(datetime(2027, 1, 3, 12, tzinfo=NY)), date(2026, 12, 31))
        self.assertEqual(done(datetime(2027, 1, 4, 11, tzinfo=NY)), date(2026, 12, 31))
        self.assertEqual(done(datetime(2027, 1, 4, 16, 1, tzinfo=NY)), date(2027, 1, 4))

    def test_note_names_the_session_and_flags_an_older_close(self):
        note = lambda value, now=HOLIDAY: market._index_date_note({"datetime": value}, now)
        self.assertEqual(note("2026-12-31"), "إغلاق الخميس 31 ديسمبر")
        self.assertEqual(note("2026-12-30"), "إغلاق الأربعاء 30 ديسمبر • ولم يصل إغلاق أحدث")
        self.assertEqual(note("2027-01-02T10:00:00Z", datetime(2027, 1, 2, 9, tzinfo=NY)), "إغلاق الخميس 31 ديسمبر")
        self.assertIn("جلسة اليوم", note(STAMP(2027, 1, 4, 11), datetime(2027, 1, 4, 11, 5, tzinfo=NY)))
        self.assertIsNone(note(None))

    def test_provider_timestamps_become_new_york_dates(self):
        self.assertEqual(market._index_quote_date(STAMP(2026, 12, 31, 16)), date(2026, 12, 31))
        self.assertEqual(market._index_quote_date(STAMP(2026, 12, 31, 16) * 1000), date(2026, 12, 31))
        self.assertIsNone(market._index_quote_date("not a date"))

    def test_vix_is_requested(self):
        self.assertIn("VIX", [symbol for symbol, _ in market._TICKER_SYMBOLS])


class IndicatorSourceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixed = patch.object(market, "_last_completed_session", lambda now=None: date(2026, 12, 31))
        fixed.start()
        self.addCleanup(fixed.stop)

    async def _macro(self, symbol, **sources):
        names = ("_fmp_index_quote", "_fmp_quote", "_finnhub_quote", "_xaus_index_quote", "_fred_index_quote", "_stooq_quote")
        mocks = {name: AsyncMock(return_value=sources.get(name)) for name in names}
        with patch.multiple(market, **mocks):
            return await market.macro_quote(symbol), mocks

    async def test_newest_close_wins_over_a_lagging_source(self):
        old = {"price": 7331.44, "datetime": "2026-12-30", "source": "old"}
        new = {"price": 7265.61, "datetime": "2026-12-31", "source": "new"}
        result, _ = await self._macro("SPX", _fmp_quote=old, _xaus_index_quote=new, _fred_index_quote=old)
        self.assertEqual(result["price"], 7265.61)
        result, _ = await self._macro("DJI", _fred_index_quote=old, _stooq_quote=new)
        self.assertEqual(result["price"], 7265.61)

    async def test_current_primary_quote_needs_no_fallback(self):
        result, mocks = await self._macro("SPX", _fmp_index_quote={"price": 7265.61, "datetime": STAMP(2026, 12, 31, 16)})
        self.assertEqual(result["price"], 7265.61)
        mocks["_xaus_index_quote"].assert_not_called()

    async def test_old_close_is_still_shown_when_nothing_newer_exists(self):
        result, _ = await self._macro("VIX", _fred_index_quote={"price": 16.82, "datetime": "2026-12-30"})
        self.assertEqual(result["price"], 16.82)
        self.assertTrue(result["stale"])

    async def test_xaus_index_bars_give_price_change_and_date(self):
        payload = {"points": [{"t": 1798641000, "c": 24729.82}, {"t": 1798727400, "c": 24493.17}, {"t": None, "c": 1}]}
        with patch.object(market, "_xaus_json", AsyncMock(return_value=payload)):
            result = await market._xaus_index_quote("IXIC")
        self.assertEqual((result["price"], result["datetime"]), (24493.17, "2026-12-31"))
        self.assertAlmostEqual(result["change_pct"], -0.957, places=3)
        self.assertIsNone(await market._xaus_index_quote("DJI"))

    async def test_gold_change_uses_only_a_finished_day(self):
        points = [{"d": "2026-12-30", "c": 3525.61}, {"d": "2026-12-31", "c": 3584.0}]
        for updated, expected in (("2027-01-01T06:00:00Z", (3577.63 / 3584.0 - 1) * 100), ("2026-12-31T16:01:44Z", None)):
            with patch.object(market, "_xaus_json", AsyncMock(return_value={"updated_at": updated, "points": points})):
                value = await market._xaus_gold_change(3577.63, "2027-01-01T17:40:32Z")
            if expected is None:
                self.assertIsNone(value)
            else:
                self.assertAlmostEqual(value, expected, places=6)
        with patch.object(market, "_xaus_json", AsyncMock(return_value=None)):
            self.assertIsNone(await market._xaus_gold_change(3577.63, "2027-01-01T17:40:32Z"))

    async def test_fred_reads_the_current_date_column(self):
        class Client:
            def __init__(self, *a, **k): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def get(self, *a, **k):
                class R:
                    text = "observation_date,VIXCLS\n2026-12-29,15.55\n2026-12-30,16.82\n2026-12-31,\n"
                    def raise_for_status(self): pass
                return R()
        with patch.object(market, "_FRED_CACHE", {}), patch.object(market.httpx, "AsyncClient", Client):
            result = await market._fred_index_quote("VIX")
        self.assertEqual((result["price"], result["datetime"]), (16.82, "2026-12-30"))

    async def test_lagging_refresh_does_not_replace_a_newer_close(self):
        newer = {"symbol": "SPX", "price": 7265.61, "datetime": "2026-12-31"}
        older = {"symbol": "SPX", "price": 7331.44, "datetime": "2026-12-30"}
        cache = {"SPX": dict(newer)}
        with patch.object(market, "_TICKER_CACHE", cache), patch.object(market, "_TICKER_SYMBOLS", [("SPX", "S&P 500")]), \
                patch.object(market, "macro_quote", AsyncMock(return_value=older)):
            await market._refresh_ticker_cache()
        self.assertEqual(cache["SPX"]["price"], 7265.61)


if __name__ == "__main__":
    unittest.main()
