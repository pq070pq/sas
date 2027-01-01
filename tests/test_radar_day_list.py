import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.radar_lifecycle import day_radar_stock

ACTIVE = {
    "radar_active": True, "channel_gate": {"passed": True}, "price": 2.5, "quality_score": {"score": 71.26},
    "classification": {"opportunity_status": "confirmed", "confirmation_ready": True, "momentum_section": "breakout"},
    "targets": {"targets": [3.1], "exit": 2.2, "internal_note": "x"}, "candles": [1, 2, 3],
}


class DayStockTests(unittest.TestCase):
    def test_active_signal_is_confirmed_only_on_its_own_day(self):
        self.assertEqual(day_radar_stock(ACTIVE, "abc")["opportunity_status"], "confirmed")
        self.assertEqual(day_radar_stock(ACTIVE, "abc", is_today=False)["opportunity_status"], "watch")
        self.assertEqual(day_radar_stock({**ACTIVE, "radar_active": False}, "abc")["opportunity_status"], "watch")

    def test_card_is_compact_and_keeps_observed_values(self):
        item = day_radar_stock(ACTIVE, "abc", "2026-12-31T15:00:00+00:00")
        self.assertEqual((item["symbol"], item["price"], item["quality_score"]), ("ABC", 2.5, 71.3))
        self.assertEqual(item["targets"], {"targets": [3.1], "exit": 2.2})
        self.assertNotIn("candles", item)
        self.assertNotIn("opportunity_status", item["classification"])

    def test_missing_numbers_are_not_invented(self):
        item = day_radar_stock({"quality_score": "nan"}, "abc")
        for key in ("price", "quality_score", "targets", "change_pct"):
            self.assertNotIn(key, item)
        self.assertIsNone(day_radar_stock("bad", "abc"))


class RadarDayQueryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app import main
        from app.db import RadarSignal
        self.main = main
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(RadarSignal.__table__.create)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            for symbol, day, payload in (
                ("OLD", "2026-12-30", "{}"), ("WAIT", "2026-12-31", json.dumps({"quality_score": 90})),
                ("LIVE", "2026-12-31", json.dumps(ACTIVE)), ("BROKEN", "2026-12-31", "{not json"),
            ):
                db.add(RadarSignal(symbol=symbol, session_date=day, payload=payload, created_at=datetime.now(timezone.utc)))
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def _day(self, session_date):
        with patch.object(self.main, "SessionLocal", self.sessions):
            return await self.main._radar_day(session_date)

    async def test_today_lists_only_today_with_confirmed_first(self):
        day = await self._day("2026-12-31")
        self.assertTrue(day["is_today"])
        self.assertEqual([x["symbol"] for x in day["stocks"]], ["LIVE", "WAIT"])

    async def test_closed_day_falls_back_to_last_session_as_watch_only(self):
        day = await self._day("2027-01-01")
        self.assertEqual((day["session_date"], day["is_today"]), ("2026-12-31", False))
        self.assertEqual({x["opportunity_status"] for x in day["stocks"]}, {"watch"})

    async def test_no_history_is_empty(self):
        self.assertEqual((await self._day("2020-01-01"))["stocks"], [])


if __name__ == "__main__":
    unittest.main()
