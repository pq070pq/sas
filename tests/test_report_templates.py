import ast
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app import reporting as r

APP = Path(__file__).resolve().parents[1] / "app"


class ReportTemplateTests(unittest.TestCase):
    def test_no_report_text_is_built_at_import_time(self):
        """Regression: RADAR_STATUS froze its date when the server started."""
        builders = {"riyadh_timestamp", "report_clock", "report_header", "radar_status_report"}
        for path in APP.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                calls = {n.func.id for n in ast.walk(node)
                         if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
                self.assertFalse(calls & builders, f"{path.name}:{node.lineno}")

    def test_radar_status_time_changes_between_sends(self):
        with patch.object(r, "report_clock", side_effect=["A-TIME", "B-TIME"]):
            self.assertIn("A-TIME", r.radar_status_report(12))
            self.assertIn("B-TIME", r.radar_status_report(12))

    def test_clock_is_riyadh_12_hour(self):
        self.assertEqual(r.report_clock(datetime(2026, 12, 21, 14, 42, tzinfo=timezone.utc)),
                         "2026-12-21 • 5:42 م")
        self.assertEqual(r.report_clock(datetime(2026, 12, 21, 21, 5)), "2026-12-22 • 12:05 ص")

    def test_opportunity_shows_only_supplied_levels(self):
        text = r.opportunity_report("AB<", entry=4.2, targets=[4.52, 4.8], stop=3.95,
                                    target_basis="مقاومة فنية مرصودة", dollar_volume=8.4e6, rvol=5.2)
        for part in ("AB&lt;", "4.52$", "ربح 7.6%", "ربح 14.3%", "خسارة 6.0%", "8.4 مليون$", "مقاومة"):
            self.assertIn(part, text)
        self.assertNotIn("3️⃣", text)
        self.assertIn(r.STOCK_DISCLAIMER, text)
        empty = r.opportunity_report("ABCD", entry=4.2)
        self.assertIn("الهدف:</b> غير متوفر", empty)
        self.assertIn("الوقف:</b> غير متوفر", empty)

    def test_closed_states_do_not_look_live(self):
        for state in ("stopped", "expired", "target"):
            text = r.opportunity_report("ABCD", entry=4.2, targets=[4.5], stop=4, state=state, achieved=1)
            self.assertNotIn("فرصة مؤكدة", text)

    def test_daily_summary_counts_losses_and_untracked(self):
        text = r.daily_summary_report([
            {"symbol": "UP", "entry": 1, "price": 1.1, "achieved": 1, "status": "target1"},
            {"symbol": "DN", "entry": 1, "price": 0.9, "achieved": 0, "status": "failed"},
            {"symbol": "NA", "entry": None, "price": None, "achieved": 0, "status": None},
        ], "2026-12-21")
        for part in ("الفرص:</b> 3", "حققت هدفًا:</b> 1", "ضربت الوقف:</b> 1", "بلا نتيجة متابعة:</b> 1",
                     "ربح 10.0%", "خسارة 10.0%"):
            self.assertIn(part, text)


if __name__ == "__main__":
    unittest.main()
