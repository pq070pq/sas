import unittest

from app.jobs import _compact_radar_report


class SecRadarContextTests(unittest.TestCase):
    def test_sec_filings_are_displayed_as_context_with_official_links(self):
        report = _compact_radar_report(
            "ABCD",
            {"price": 2.5, "change_pct": 3.0},
            {
                "sec_edgar": {
                    "source": "SEC EDGAR",
                    "filings": [
                        {
                            "form": "8-K",
                            "filed": "2026-11-16",
                            "url": "https://www.sec.gov/Archives/edgar/data/123/abc/form8k.htm",
                        }
                    ],
                }
            },
            {"score": 70, "pass": True},
            {"momentum_section": "movement"},
        )
        self.assertIn("إفصاحات SEC الرسمية", report)
        self.assertIn("8-K · 2026-11-16", report)
        self.assertIn("https://www.sec.gov/Archives/edgar/data/123/abc/form8k.htm", report)

    def test_sec_context_without_filings_does_not_add_empty_section(self):
        report = _compact_radar_report(
            "ABCD",
            {"price": 2.5},
            {"sec_edgar": {"source": "SEC EDGAR", "filings": []}},
            {"score": 70, "pass": True},
            {"momentum_section": "movement"},
        )
        self.assertNotIn("إفصاحات SEC الرسمية", report)


if __name__ == "__main__":
    unittest.main()
