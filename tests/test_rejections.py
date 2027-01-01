import json
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import main, rejections
from app.db import Base, RadarSignal, RejectedCandidate

NY = rejections.NY


def ny(day, hour, minute=0):
    return datetime(2027, 1, day, hour, minute, tzinfo=NY)


def bars(start, end, path):
    """One flat bar a minute; ``path`` overrides (high, low, close) by minute."""
    out, stamp, n = [], start, 0
    while stamp < end:
        high, low, close = path.get(n, (1.0, 1.0, 1.0))
        out.append((stamp, 1.0, high, low, close))
        stamp, n = stamp + timedelta(minutes=1), n + 1
    return out


class WindowTests(unittest.TestCase):
    def test_moves_belong_to_the_right_session(self):
        self.assertEqual(rejections.market_day(ny(5, 1)), date(2027, 1, 4))
        self.assertEqual(rejections.market_day(ny(1, 2)), date(2026, 12, 31))
        self.assertEqual(rejections.market_day(ny(4, 5)), date(2027, 1, 4))

    def test_watch_starts_at_the_rejection_or_the_next_session(self):
        self.assertEqual(rejections.watch_window(ny(4, 11)), (ny(4, 11), ny(4, 16)))
        self.assertEqual(rejections.watch_window(ny(4, 22)), (ny(5, 9, 30), ny(5, 16)))
        self.assertEqual(rejections.watch_window(ny(5, 2)), (ny(5, 9, 30), ny(5, 16)))
        self.assertEqual(rejections.watch_window(ny(1, 0, 30)), (ny(4, 9, 30), ny(4, 16)))


class MeasureTests(unittest.TestCase):
    start, end = ny(4, 10), ny(4, 16)

    def first(self, path):
        return rejections.measure(bars(self.start, self.end, path), self.start, self.end)["first"]

    def test_which_side_came_first(self):
        self.assertEqual(self.first({5: (1.12, 1, 1.1), 9: (1, .9, .9)}), "up")
        self.assertEqual(self.first({5: (1, .92, .95), 9: (1.2, 1, 1.1)}), "down")
        self.assertEqual(self.first({5: (1.2, .9, 1)}), "down")
        self.assertEqual(self.first({5: (1.05, .97, 1)}), "none")

    def test_partial_data_is_not_measured(self):
        complete = bars(self.start, self.end, {})
        self.assertIsNone(rejections.measure(complete[60:], self.start, self.end))
        self.assertIsNone(rejections.measure(complete[:-60], self.start, self.end))


def blocked(symbol, *blocks, **extra):
    return {"symbol": symbol, "price": 2.0, "change_pct": 40, "volume": 1e6,
            "smart_levels_reasons": ["RVOL قوي", *("حظر: " + b for b in blocks)], **extra}


class CollectTests(unittest.TestCase):
    def test_each_kind_of_rejection_keeps_its_own_reason(self):
        movers = [{"symbol": s, "price": p, "change_pct": c, "volume": 9e5, "previous_close": pc} for s, p, c, pc in (
            ("JLHL", 28.0, 47, 19.12), ("LATE", 2.0, 60, 1.25), ("CALM", 2.0, 5, 1.9), ("WNW", 5.3, 770, .6), ("GOOD", 2.0, 30, 1.5))]
        found = rejections.collect(
            {"filtered_examples": [blocked("WNW", "إنهاك ADR"), {"symbol": "SEAT", "reason": "سيولة/RVOL غير كافية لتأكيد الفرصة"}]},
            [{"symbol": "GOOD", "price": 2}, {"symbol": "NOQT", "price": 2, "channel_gate": {"passed": False, "reason": "بيانات السعر/الحجم الحي غير متاحة"}}],
            movers)
        self.assertEqual({k: v["codes"] for k, v in found.items()}, {
            "WNW": ["adr"], "SEAT": ["volume"], "NOQT": ["live_price"], "JLHL": ["range"], "LATE": ["not_reached"]})


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        patcher = patch.object(rejections, "SessionLocal", self.sessions)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def _record(self, now, change):
        with patch.object(rejections, "_market_movers", AsyncMock(return_value=[])):
            return await rejections.record_cycle({"filtered_examples": [blocked("WNW", "إنهاك ADR", change_pct=change)]}, [], now)

    async def test_first_rejection_is_kept_then_measured_over_two_sessions(self):
        self.assertEqual(await self._record(ny(4, 10), 40), 1)
        self.assertEqual(await self._record(ny(4, 11), 90), 0)
        data = bars(ny(4, 9, 30), ny(4, 16), {60: (1.3, 1, 1.2)}) + bars(ny(5, 9, 30), ny(5, 16), {10: (1.0, .8, .9)})
        with patch.object(rejections, "_minute_bars", AsyncMock(return_value=data)):
            self.assertEqual((await rejections.evaluate_due(ny(4, 15)))["checked"], 0)
            self.assertEqual((await rejections.evaluate_due(ny(4, 17)))["measured"], 1)
            await rejections.evaluate_due(ny(5, 17))
        async with self.sessions() as db:
            row = (await db.execute(select(RejectedCandidate))).scalar_one()
        self.assertEqual((row.change_pct, row.max_change_pct, row.high_pct, row.first_move), (40, 90, 30.0, "up"))
        self.assertEqual((row.next_low_pct, row.state), (-20.0, "done"))

    async def test_missing_bars_never_become_a_result(self):
        await self._record(ny(4, 10), 40)
        with patch.object(rejections, "_minute_bars", AsyncMock(side_effect=RuntimeError())):
            await rejections.evaluate_due(ny(4, 17))
            await rejections.evaluate_due(ny(7, 17))
        async with self.sessions() as db:
            row = (await db.execute(select(RejectedCandidate))).scalar_one()
        self.assertEqual((row.state, row.first_move), ("unavailable", None))

    async def test_subscribers_see_reasons_and_not_accepted_stocks(self):
        async with self.sessions() as db:
            for symbol, change in (("WNW", 763), ("COPR", 150), ("SLOW", 12)):
                db.add(RejectedCandidate(symbol=symbol, session_date="2027-01-04", first_seen_at=ny(4, 10), price=2, max_change_pct=change, reasons='["adr", "no_setup"]'))
            db.add(RadarSignal(symbol="COPR", session_date="2027-01-04", payload="{}"))
            await db.commit()
            rows = await rejections.strong_rejected(db, "2027-01-04", "2027-01-04")
        self.assertEqual([(r["symbol"], r["reason"]) for r in rows], [("WNW", rejections.REASONS["adr"])])
        self.assertEqual(set(rows[0]), {"symbol", "session_date", "price", "change_pct", "reason"})

    async def _alerts(self, now=None, price=6.0, **quote):
        send = AsyncMock(return_value={"message_id": 1})
        live = {"price": price, "previous_close": 2.0, "quote_fresh": True, **quote}
        with patch.object(rejections.settings, "telegram_channel_id", "c"), patch.object(rejections.settings, "telegram_bot_token", "t"), \
                patch("app.telegram.send_message", send), \
                patch("app.speculative_radar._finnhub_session_quote", AsyncMock(return_value=live)):
            await rejections.publish_alerts(now or ny(4, 11))
        return [call.args[1] for call in send.await_args_list]

    async def test_notice_is_live_labelled_limited_and_sent_once(self):
        async with self.sessions() as db:
            for n in range(8):
                db.add(RejectedCandidate(symbol=f"UP{n}", session_date="2027-01-04", first_seen_at=ny(4, 10), max_change_pct=60 + n, reasons='["adr"]'))
            db.add(RejectedCandidate(symbol="SENT", session_date="2027-01-04", first_seen_at=ny(4, 10), max_change_pct=99, reasons='["adr"]'))
            db.add(RadarSignal(symbol="SENT", session_date="2027-01-04", payload="{}", telegram_message_id=5))
            await db.commit()
        for blocked_case in (dict(now=ny(4, 9, 35)), dict(now=ny(4, 17)), dict(price=2.5), dict(quote_fresh=False), dict(previous_close=None)):
            self.assertEqual(await self._alerts(**blocked_case), [])
        texts = await self._alerts()
        self.assertEqual(len(texts), rejections.ALERTS_PER_DAY)
        self.assertIn("UP7", texts[0])
        self.assertIn(rejections.REASONS["adr"], texts[0])
        self.assertIn("ليست فرصة معتمدة", texts[0])
        for level in ("الدخول:</b>", "الهدف:</b>", "الوقف:</b>"):
            self.assertNotIn(level, texts[0])
        self.assertFalse(any("SENT" in text for text in texts))
        self.assertEqual(await self._alerts(), [])

    async def test_stale_hours_are_not_recorded(self):
        for moment in (ny(4, 7), ny(4, 9, 35), ny(4, 22), ny(1, 11), ny(2, 11)):
            self.assertEqual(await self._record(moment, 40), 0)
        self.assertEqual(await self._record(ny(4, 9, 50), 40), 1)

    async def test_report_is_for_the_owner(self):
        async with self.sessions() as db:
            with patch.object(main.settings, "owner_telegram_id", 1):
                self.assertEqual((await main.radar_rejections(14, {"id": 1}, db))["total"]["rejected"], 0)
                with self.assertRaises(HTTPException) as refused:
                    await main.radar_rejections(14, {"id": 2}, db)
        self.assertEqual(refused.exception.status_code, 403)


class ReportTests(unittest.TestCase):
    def test_every_rule_counts_and_sole_reasons_stand_apart(self):
        def row(symbol, codes, move):
            return SimpleNamespace(symbol=symbol, session_date="d", reasons=json.dumps(codes), first_move=move, state="done" if move else "waiting",
                                   ref_price=1, high_pct=20, low_pct=-1, end_pct=5, next_end_pct=None)
        report = rejections.report_by_reason(
            [row("A", ["adr"], "up"), row("B", ["adr", "no_setup"], "down"), row("C", ["adr"], None), row("SENT", ["adr"], "up")], {("SENT", "d")})
        self.assertEqual({k: report["total"][k] for k in ("rejected", "measured", "up", "down", "waiting")}, {"rejected": 3, "measured": 2, "up": 1, "down": 1, "waiting": 1})
        adr = report["reasons"][0]
        self.assertEqual((adr["code"], adr["rejected"], adr["only"], adr["only_up"]), ("adr", 3, 1, 1))
        self.assertEqual([m["symbol"] for m in report["missed"]], ["A"])


if __name__ == "__main__":
    unittest.main()
