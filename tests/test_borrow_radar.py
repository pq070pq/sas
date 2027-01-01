import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import borrow_radar
from app.borrow_radar import _BorrowTableParser, _history_rows, _number

PAGE = ("<p>As of 2026-11-15 05:44:13 PM EST, there were 1,200 shares available with a fee of 377.39%.</p><table>"
        "<tr><td>2026-11-14 11:28:09 PM EST</td><td>370</td><td>0</td><td>-373</td></tr>"
        "<tr><td>2026-11-15  05:44:13 PM EST</td><td>377.39</td><td>1,200</td><td>-373.51</td></tr></table>")


class BorrowRadarParsingTests(unittest.TestCase):
    def test_number_handles_commas_and_percent(self):
        self.assertEqual(_number("1,234.50%"), 1234.5)
        self.assertIsNone(_number("not available"))

    def test_history_rows_extracts_borrow_table_values(self):
        rows = [
            ["Updated", "Fee %", "Available", "Rebate %"],
            ["2026-11-14 11:28:09 PM EST", "377.39", "0", "-373.51"],
            ["2026-11-13 06:36:27 PM EST", "377.39", "200", "-373.51"],
        ]
        result = _history_rows(rows)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["borrow_fee_pct"], 377.39)
        self.assertEqual(result[0]["available_shares"], 0)
        self.assertEqual(result[1]["available_shares"], 200)

    def test_html_parser_collects_table_cells_and_page_text(self):
        parser = _BorrowTableParser()
        parser.feed(
            "<p>As of 2026-11-15 05:44:13 PM EST, there were 0 shares available "
            "with a fee of 377.39%.</p><table><tr><td>2026-11-14 11:28:09 PM EST"
            "</td><td>377.39</td><td>0</td><td>-373.51</td></tr></table>"
        )
        self.assertEqual(len(_history_rows(parser.rows)), 1)
        self.assertIn("there were 0 shares available", " ".join(parser.text_parts))

    def test_page_is_read_newest_first_with_its_own_rebate(self):
        latest, history = borrow_radar.parse_borrow_page(PAGE)
        self.assertEqual((latest["available_shares"], latest["borrow_fee_pct"], latest["rebate_pct"]), (1200, 377.39, -373.51))
        self.assertEqual([row["available_shares"] for row in history], [1200, 0])
        self.assertIsNone(borrow_radar.parse_borrow_page("<p>Create Account</p>"))

    def test_old_or_undated_reading_is_marked_stale(self):
        now = datetime(2026, 11, 17, 12, tzinfo=ZoneInfo("America/New_York"))
        self.assertFalse(borrow_radar.is_stale("2026-11-15 05:44:13 PM EST", now))
        self.assertTrue(borrow_radar.is_stale("2026-01-06 08:41:55 PM EST", now))
        self.assertTrue(borrow_radar.is_stale("unknown", now))


class BorrowVenueTests(unittest.IsolatedAsyncioTestCase):
    async def _fetch(self, pages):
        calls = []

        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url):
                venue = url.split("/symbol/")[1].split("-")[0]
                calls.append(venue)
                text = pages.get(venue)
                return SimpleNamespace(status_code=200 if text else 404, text=text, raise_for_status=lambda: None)

        with patch.object(borrow_radar.httpx, "AsyncClient", Client), \
                patch.object(borrow_radar, "_CACHE", {}), patch.object(borrow_radar, "_LOCKS", {}):
            return await borrow_radar.fetch_borrow_data("gme", "nasdaq"), calls

    async def test_wrong_exchange_is_corrected(self):
        payload, calls = await self._fetch({"nyse": PAGE})
        self.assertEqual((payload["exchange"], calls), ("NYSE", ["nasdaq", "nyse"]))
        self.assertTrue(payload["stale"])

    async def test_unknown_symbol_is_reported_as_missing(self):
        with self.assertRaises(LookupError):
            await self._fetch({})


if __name__ == "__main__":
    unittest.main()
