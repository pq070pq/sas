import unittest
from pathlib import Path

from app.reporting import _format_market_timestamp, report_asset_header, report_footer, report_header, stock_identity


class UnifiedReportingTests(unittest.TestCase):
    def test_stock_identity_omits_unverified_price_and_escapes_input(self):
        lines = stock_identity(
            "<NVDA>",
            strategy="اختراق",
            status="فرصة مؤكدة",
            price=None,
            change=None,
            source="",
            updated_at="",
        )
        joined = "\n".join(lines)
        self.assertIn("&lt;NVDA&gt;", joined)
        self.assertNotIn("السعر المرصود", joined)
        self.assertNotIn("مصدر السعر", joined)

    def test_stock_identity_includes_verified_market_metadata(self):
        joined = "\n".join(stock_identity(
            "NVDA", strategy="زخم", status="فرصة مؤكدة",
            price=125.5, change=2.25, source="Provider A",
            updated_at="2026-11-28 10:30",
        ))
        self.assertIn("$125.5", joined)
        self.assertIn("+2.25%", joined)
        self.assertIn("Provider A", joined)
        self.assertIn("2026-11-28 10:30", joined)

    def test_provider_epoch_timestamp_is_rendered_as_riyadh_time(self):
        joined = "\\n".join(stock_identity(
            "AMBP", price=4.56, updated_at=1797000046,
        ))
        self.assertIn("2026-12-11 17:40 بتوقيت الرياض", joined)
        self.assertNotIn("1797000046", joined)

    def test_footer_keeps_stock_and_informational_disclaimers_separate(self):
        stock = "\n".join(report_footer(kind="stock", shariah=True))
        market = "\n".join(report_footer(kind="market"))
        self.assertIn("قرار التداول وإدارة المخاطر", stock)
        self.assertIn("شرعية السهم مسؤوليتك", stock)
        self.assertNotIn("شرعية السهم", market)
        self.assertIn("تحديث معلوماتي", market)
        trading = "\n".join(report_footer(kind="trading"))
        self.assertIn("قرار التداول وإدارة المخاطر", trading)

    def test_weekly_report_shows_momentum_and_honest_results(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "jobs.py").read_text(encoding="utf-8")
        start = source.index("async def weekly_radar_report():")
        end = source.index("# Compatibility export:", start)
        block = source[start:end]
        self.assertIn("موجز زخم الأسهم الأسبوعي", block)
        self.assertIn("أبرز تحركات الزخم المسجلة", block)
        self.assertIn("الحركة {row['change_pct']:+.2f}%", block)
        # Results, losses included, come from the same calculation as the app page.
        self.assertIn("نتائج الإشارات المنشورة", block)
        self.assertIn("weekly_result_lines", block)


    def test_radar_report_is_momentum_only_and_hides_price_targets(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")
        start = source.index("def build_report(")
        end = source.index("\ndef _money(", start)
        block = source[start:end]
        self.assertIn("رصد حركة زخم الأسهم", block)
        self.assertIn("قراءة الزخم", block)
        self.assertIn("لا يعد توصية شراء أو بيع", block)
        self.assertIn("مخاطر التداول مسؤولية المتداول", block)
        self.assertIn("السعر الحالي:", block)
        self.assertIn("ضغط الشراء:", block)
        self.assertNotIn("الأهداف الفنية", block)
        self.assertNotIn("الوقف الفني", block)
        self.assertNotIn("هدف المحللين", block)

    def test_asset_header_omits_independent_stock_radar_subtitle(self):
        joined = "\\n".join(report_asset_header("رادار العطلات", as_of="2026-11-28 23:09"))
        self.assertNotIn("رصد معلوماتي مستقل عن فرص الأسهم", joined)
        self.assertIn("رادار العطلات", joined)
        self.assertIn("2026-11-28 23:09", joined)

    def test_header_has_consistent_brand_and_metadata(self):
        joined = "\n".join(report_header(
            "فرصة رادار موحد", session="السوق الرسمي",
            as_of="2026-11-28 17:00 بتوقيت الرياض",
        ))
        self.assertIn("SAS PRO", joined)
        self.assertIn("السوق الرسمي", joined)
        self.assertIn("2026-11-28 17:00", joined)


if __name__ == "__main__":
    unittest.main()
