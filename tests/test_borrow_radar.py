import unittest

from app.borrow_radar import _BorrowTableParser, _history_rows, _number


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


if __name__ == "__main__":
    unittest.main()
