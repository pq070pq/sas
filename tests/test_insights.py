import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import insiders, main, performance, sec_filings, watchlist
from app.db import Base, RadarOutcome, RadarSignal, WatchlistItem


def outcome(status, achieved=0, **extra):
    return SimpleNamespace(**{
        "status": status, "achieved_target": achieved, "entry_price": 2.0, "exit_level": 1.8,
        "target1": 2.2, "target2": 2.4, "target3": None, "target4": None, "target5": None, **extra})


def signal(payload="{}"):
    return SimpleNamespace(symbol="abcd", session_date="2026-12-30", payload=payload)


class PerformanceTests(unittest.TestCase):
    def test_every_signal_lands_in_one_group_with_losses_counted(self):
        rows = [performance.classify_signal(signal(p), o) for p, o in (
            ("{}", outcome("target1", 1)), ("{}", outcome("failed", 1)), ("{}", outcome("failed")),
            ("{}", outcome("active")), ("{}", None),
            ('{"strategy_cancel_reason": "%s"}' % performance.WINDOW_EXPIRED, outcome("expired")),
            ("{bad", outcome("expired")),
        )]
        self.assertEqual([r["group"] for r in rows], ["target", "target", "stop", "open", "open", "no_result", "not_counted"])
        self.assertEqual([r["running"] for r in rows[:2]], [True, False])
        total = performance.summarize(rows)
        self.assertEqual((total["target"], total["stop"], total["decided"], total["hit_rate"]), (2, 1, 3, 66.7))
        self.assertEqual((total["average_target_pct"], total["average_stop_pct"]), (10.0, -10.0))
        self.assertTrue(total["small_sample"])
        self.assertEqual(sum(total[g] for g in performance.GROUPS), total["published"])

    def test_no_decided_signal_means_no_rate(self):
        self.assertIsNone(performance.summarize([])["hit_rate"])

    def test_week_is_sunday_to_saturday(self):
        self.assertEqual(performance.last_week(date(2027, 1, 2)), ("2026-12-27", "2027-01-02"))
        self.assertEqual(performance.last_week(date(2027, 1, 8)), ("2026-12-27", "2027-01-02"))


FORM4 = """<?xml version="1.0"?><ownershipDocument><issuer><issuerCik>0000000077</issuerCik></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>DOE JANE</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>CEO</officerTitle></reportingOwnerRelationship></reportingOwner>
<aff10b5One>1</aff10b5One><nonDerivativeTable>
<nonDerivativeTransaction><transactionDate><value>2026-12-20</value></transactionDate><transactionCoding><transactionCode>S</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>100</value></transactionShares><transactionPricePerShare><value>2.5</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction>
<nonDerivativeTransaction><transactionDate><value>2026-12-21</value></transactionDate><transactionCoding><transactionCode>A</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>500</value></transactionShares><transactionPricePerShare><value>0</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction>
</nonDerivativeTable></ownershipDocument>"""


class InsiderTests(unittest.IsolatedAsyncioTestCase):
    def test_grants_are_not_called_purchases(self):
        rows = insiders.parse_form4(FORM4, 77)
        self.assertEqual([(r["kind"], r["value"], r["planned"]) for r in rows], [("sell", 250.0, True), ("other", None, False)])
        self.assertEqual(rows[0]["role"], "CEO")
        self.assertEqual(insiders.parse_form4(FORM4, 78), [])

    async def test_raw_document_is_read_and_failures_mark_the_list_incomplete(self):
        filed = sec_filings._today().isoformat()
        rows = [{"form": "4", "filed": filed, "items": [], "url": f"https://www.sec.gov/Archives/edgar/data/77/{n}/xslF345X05/f.xml"} for n in (1, 2)]
        reader = AsyncMock(side_effect=[FORM4, None])
        with patch.object(sec_filings, "_filings", AsyncMock(return_value=rows)), patch.object(sec_filings, "_cik", AsyncMock(return_value=77)), \
                patch.object(sec_filings, "_get_text", reader), patch.object(insiders, "_documents", {}), patch.object(insiders, "_results", {}):
            result = await insiders.insider_transactions("ABCD")
        self.assertEqual(reader.await_args_list[0].args[0], "https://www.sec.gov/Archives/edgar/data/77/1/f.xml")
        self.assertEqual((result["sells"], result["sell_value"], result["buys"], result["complete"]), (1, 250.0, 0, False))


def described(name):
    return {"form": "8-K", "filed": "2026-12-30", "items": ["2.02"], "url": f"https://www.sec.gov/{name}"}


class WatchlistRuleTests(unittest.TestCase):
    def test_first_look_and_lost_marker_never_report_old_filings(self):
        rows = [described("c"), described("b"), described("a")]
        self.assertEqual(watchlist.new_filings(rows, None), ([], "https://www.sec.gov/c"))
        self.assertEqual([r["url"][-1] for r in watchlist.new_filings(rows, "https://www.sec.gov/a")[0]], ["c", "b"])
        self.assertEqual(watchlist.new_filings(rows, "https://www.sec.gov/gone")[0], [])
        self.assertEqual(len(watchlist.new_filings(rows[:1], "-")[0]), 1)

    def test_suggested_levels_are_the_nearest_confirmed_ones(self):
        data = {"status": "ok", "price": 10, "resistance_levels": [14, 11], "support_levels": [7, 9, 12]}
        self.assertEqual(watchlist.nearest_levels(data), (10, 11, 9))
        self.assertEqual(watchlist.nearest_levels(None), (None, None, None))


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def _save(self, db, symbol, body, user=7):
        request = SimpleNamespace(json=AsyncMock(return_value=body))
        levels = {"status": "ok", "price": 10, "resistance_levels": [11], "support_levels": [9]}
        with patch.object(main, "shared_technical_targets", AsyncMock(return_value=levels)):
            return await main.watchlist_save(symbol, request, {"id": user}, db)

    async def test_list_is_private_limited_and_validated(self):
        async with self.sessions() as db:
            added = await self._save(db, "nvda", {})
            self.assertEqual((added["symbol"], added["alert_above"], added["alert_below"]), ("NVDA", 11, 9))
            changed = await self._save(db, "NVDA", {"alert_above": 12.5, "alert_below": None})
            self.assertEqual((changed["created"], changed["alert_above"], changed["alert_below"]), (False, 12.5, None))
            for bad in (-1, "x", True):
                with self.assertRaises(HTTPException):
                    await self._save(db, "NVDA", {"alert_above": bad})
            self.assertEqual((await main.watchlist_get({"id": 8}, db))["items"], [])
            await main.watchlist_delete("NVDA", {"id": 8}, db)
            self.assertEqual(len((await main.watchlist_get({"id": 7}, db))["items"]), 1)
            with patch.object(watchlist, "MAX_ITEMS", 1), self.assertRaises(HTTPException) as full:
                await self._save(db, "AMD", {})
            self.assertEqual(full.exception.status_code, 409)

    async def _cycle(self, allowed, price=12.0, delivered=True):
        send = AsyncMock(return_value={} if delivered else None, side_effect=None if delivered else RuntimeError("bot was blocked by the user"))
        with patch.object(watchlist, "SessionLocal", self.sessions), patch.object(watchlist, "_entitled", AsyncMock(return_value=allowed)), \
                patch.object(watchlist, "send_message", send), patch.object(watchlist, "_blocked_until", {}), \
                patch("app.sec_filings._filings", AsyncMock(return_value=[described("a")])), \
                patch("app.market_calendar.market_status", lambda: {"session": "regular"}), \
                patch("app.speculative_radar._finnhub_session_quote", AsyncMock(return_value={"price": price, "quote_fresh": True})):
            await watchlist.watchlist_cycle()
        return send

    async def test_alert_is_sent_once_only_to_entitled_subscribers(self):
        async with self.sessions() as db:
            db.add_all([WatchlistItem(telegram_id=1, symbol="NVDA", alert_above=11.0), WatchlistItem(telegram_id=2, symbol="NVDA", alert_above=11.0)])
            await db.commit()
        send = await self._cycle({1}, delivered=False)
        send = await self._cycle({1})
        self.assertEqual([call.args[0] for call in send.await_args_list], [1])
        self.assertEqual((await self._cycle({1})).await_count, 0)
        async with self.sessions() as db:
            rows = {r.telegram_id: r for r in (await db.execute(select(WatchlistItem))).scalars()}
        self.assertIsNotNone(rows[1].above_sent_at)
        self.assertIsNone(rows[2].above_sent_at)

    async def test_results_page_answers_the_owner_only(self):
        async with self.sessions() as db:
            with patch.object(main.settings, "owner_telegram_id", 1):
                self.assertEqual((await main.radar_performance(90, {"id": 1}, db))["summary"]["published"], 0)
                with self.assertRaises(HTTPException) as refused:
                    await main.radar_performance(90, {"id": 2}, db)
        self.assertEqual(refused.exception.status_code, 403)

    async def test_weekly_never_carries_signal_results(self):
        async with self.sessions() as db:
            for n, (symbol, message, status) in enumerate((("WIN", 1, "target1"), ("LOSS", 2, "failed"), ("HIDE", None, "target1")), 1):
                db.add(RadarSignal(id=n, symbol=symbol, session_date="2026-12-30", payload='{"change_pct": %d}' % n, telegram_message_id=message, created_at=datetime.now(timezone.utc)))
                db.add(RadarOutcome(radar_signal_id=n, symbol=symbol, session_date="2026-12-30", status=status, achieved_target=int(status == "target1"), target1=2.2, entry_price=2.0, exit_level=1.8))
            await db.commit()
            week = await performance.weekly(db, "2026-12-27", "2027-01-02")
            results = performance.summarize(await performance.published_results(db, "2026-12-27", "2027-01-02"))
        self.assertEqual((results["published"], results["target"], results["stop"]), (2, 1, 1))
        self.assertEqual([m["symbol"] for m in week["moves"]], ["HIDE", "LOSS", "WIN"])
        self.assertEqual(set(week), {"from", "to", "detected", "moves"})


if __name__ == "__main__":
    unittest.main()
