import asyncio
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from app import scanner, sec_filings, speculative_radar
from app.finviz_intraday_filter import evaluate_intraday_candidate

NY = ZoneInfo("America/New_York")


def day(offset):
    return (sec_filings._today() - timedelta(days=offset)).isoformat()


def filing(form, offset, items=()):
    return {"form": form, "filed": day(offset), "items": list(items), "url": "https://www.sec.gov/Archives/edgar/data/1/2/a.htm"}


def cover(*rows):
    return {"units": {"shares": [
        {"end": end, "val": val, "filed": end, "accn": accn} for end, val, accn in rows
    ]}}


class FilingLabelTests(unittest.TestCase):
    def test_submissions_are_parsed_and_described_by_declared_item(self):
        rows = sec_filings.parse_submissions({"filings": {"recent": {
            "form": ["4", "8-K", "8-K"], "filingDate": [day(0), day(1), "bad"],
            "accessionNumber": ["0-0-0", "0001-26-000002", "x"], "primaryDocument": ["f.xml", "k.htm", "z"],
            "items": ["", "3.01,9.01", ""],
        }}}, 77)
        self.assertEqual(len(rows), 2)
        latest = sec_filings.pick_latest(rows, 7)
        self.assertEqual(latest["label"], "إشعار شطب أو عدم استيفاء شروط الإدراج")
        self.assertEqual(latest["url"], "https://www.sec.gov/Archives/edgar/data/77/000126000002/k.htm")

    def test_old_and_routine_filings_are_not_shown_as_news(self):
        self.assertIsNone(sec_filings.pick_latest([filing("4", 0), filing("8-K", 9)], 7))

    def test_contact_identity_comes_from_either_setting(self):
        for user_agent, email, expected in (
            ("SAS PRO owner@site.sa", "", "owner@site.sa"), ("", "me@site.sa", "me@site.sa"),
            ("App contact@example.com", "", ""), ("", "", ""),
        ):
            with patch.object(sec_filings, "settings", SimpleNamespace(sec_user_agent=user_agent, sec_contact_email=email)):
                self.assertEqual(sec_filings.contact_email(), expected)


class SecAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name, value in (
            ("_submissions", {}), ("_shares", {}), ("_lock", asyncio.Lock()),
            ("_state", {"last": 0.0, "paused_until": 0.0, "tickers": {"ABCD": 1}, "tickers_at": time.monotonic(), "warm": None}),
            ("settings", SimpleNamespace(sec_user_agent="SAS PRO owner@site.sa", sec_contact_email="")),
        ):
            patcher = patch.object(sec_filings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def _shares(self, concept, filings):
        sec_filings._shares.clear()
        sec_filings._submissions["ABCD"] = (time.monotonic(), filings)
        with patch.object(sec_filings, "_get_json", AsyncMock(return_value=concept)):
            return await sec_filings.outstanding_shares("abcd")

    async def test_recent_undisputed_count_is_used_with_its_date(self):
        result = await self._shares(cover((day(200), 9e6, "a"), (day(40), 12e6, "b")), [filing("10-Q", 38)])
        self.assertEqual(result, {"shares_outstanding": 12e6, "as_of": day(40)})

    async def test_old_disputed_or_diluted_counts_are_rejected(self):
        for concept, filings in (
            (cover((day(170), 12e6, "a")), []),
            (cover((day(40), 12e6, "a"), (day(40), 3e6, "a")), []),
            (cover((day(40), 12e6, "a")), [filing("424B5", 5)]),
            (cover((day(40), 12e6, "a")), [filing("8-K", 5, ["3.02"])]),
            (cover((day(40), 12e6, "a")), None),
            ({}, []),
        ):
            with self.subTest(concept=concept, filings=filings):
                self.assertIsNone(await self._shares(concept, filings))

    async def test_refusal_pauses_requests(self):
        calls = []

        class Client:
            def __init__(self, **kwargs):
                self.agent = kwargs["headers"]["User-Agent"]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url):
                calls.append(self.agent)

                def refuse():
                    raise RuntimeError("refused")
                return SimpleNamespace(status_code=403, raise_for_status=refuse)

        with patch.object(sec_filings.httpx, "AsyncClient", Client):
            for _ in range(3):
                self.assertIsNone(await sec_filings._get_json("https://data.sec.gov/x.json"))
        self.assertEqual(calls, ["SAS PRO owner@site.sa"])

    async def test_cards_use_known_filings_and_load_the_rest_in_background(self):
        sec_filings._submissions["ABCD"] = (time.monotonic(), [filing("8-K", 1, ["2.02"])])
        stocks = [{"symbol": "ABCD"}, {"symbol": "WXYZ"}]
        loader = AsyncMock(return_value=[])
        with patch.object(sec_filings, "_filings", loader):
            sec_filings.attach_cached_filings(stocks)
            await sec_filings._state["warm"]
        self.assertEqual(stocks[0]["latest_filing"]["label"], "إعلان نتائج مالية")
        self.assertNotIn("latest_filing", stocks[1])
        loader.assert_awaited_once_with("WXYZ")


class SpeculativeShareRuleTests(unittest.IsolatedAsyncioTestCase):
    BASE = {"symbol": "ABCD", "price": 2.2, "volume": 900_000, "session_open": 2.0}

    def test_outstanding_shares_prove_the_rule_only_below_the_limit(self):
        values = {key: self.BASE[key] for key in ("price", "volume", "session_open")}
        self.assertTrue(evaluate_intraday_candidate(**values, float_shares=None, shares_outstanding=19e6)["eligible"])
        self.assertFalse(evaluate_intraday_candidate(**values, float_shares=None, shares_outstanding=20e6)["eligible"])
        self.assertFalse(evaluate_intraday_candidate(**values, float_shares=None)["eligible"])
        self.assertFalse(evaluate_intraday_candidate(**values, float_shares=25e6, shares_outstanding=19e6)["eligible"])

    def test_report_never_calls_outstanding_shares_float(self):
        report, _ = speculative_radar.build_speculative_report({
            **self.BASE, "shares_outstanding": 12e6, "shares_as_of": "2026-11-10",
        })
        self.assertIn("الأسهم القائمة:", report)
        self.assertIn("2026-11-10", report)
        self.assertNotIn("الأسهم الحرة:", report)
        self.assertIn("الحجم النسبي:</b> غير متوفر", report)

    def test_relative_volume_is_adjusted_for_the_time_of_day(self):
        now = datetime(2027, 1, 5, 12, 45, tzinfo=NY)
        bars = [{"datetime": f"2026-12-{d:02d}", "volume": 100} for d in range(1, 21)]
        today = {"datetime": "2027-01-05", "volume": 150}
        self.assertAlmostEqual(speculative_radar.relative_volume([*bars, today], now), 3.0)
        self.assertIsNone(speculative_radar.relative_volume(bars, now))
        self.assertIsNone(speculative_radar.relative_volume([*bars[:5], today], now))

    async def test_candidates_come_from_available_sources_when_finviz_is_closed(self):
        row = {"symbol": "ABCD", "price": 2.0, "change_pct": 12, "volume": 700_000, "exchange": "NASDAQ"}
        with patch.object(scanner, "_discover_finviz_speculative", AsyncMock(return_value=[])), \
                patch.object(scanner, "_discover_panwatch", AsyncMock(return_value=[
                    row, {**row, "symbol": "SLOW", "change_pct": 4}, {**row, "symbol": "HIGH", "price": 7}])), \
                patch.object(scanner, "_discover_us_exchanges", AsyncMock(side_effect=RuntimeError())), \
                patch.object(scanner, "_discover_openterminal", AsyncMock(return_value=[{**row, "volume": 900_000}])):
            rows = await scanner.discover_speculative_candidates()
        self.assertEqual([(r["symbol"], r["volume"]) for r in rows], [("ABCD", 900_000)])


if __name__ == "__main__":
    unittest.main()
