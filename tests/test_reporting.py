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
        self.assertIn("2026-12-11 5:40 م بتوقيت الرياض", joined)
        self.assertNotIn("1797000046", joined)

    def test_times_use_the_12_hour_clock(self):
        from datetime import datetime, timezone
        from app.market_calendar import _riyadh_hm
        from app.reporting import riyadh_datetime
        at = lambda hour, minute=0: datetime(2027, 1, 4, hour, minute, tzinfo=timezone.utc)
        self.assertEqual([_riyadh_hm(at(h, m)) for h, m in ((14, 30), (21, 0), (9, 0), (1, 5))], ["5:30 م", "12:00 ص", "12:00 م", "4:05 ص"])
        self.assertEqual(riyadh_datetime(datetime(2027, 1, 4, 21, 5)), "2027-01-05 12:05 ص")

    def _opening(self, **changes):
        from app.reporting import opening_report
        row = lambda label, price, change, note=None: {"label": label, "price": price, "change_pct": change, "note": note}
        data = dict(
            indices=[row("S&P 500", 7265.61, -0.9), row("ناسداك", 24493.17, -0.96), row("داو جونز", 49520.78, -0.88)],
            vix=row("VIX", 17.69, 5.17), assets=[row("الذهب", 3577.63, None), row("البيتكوين", None, None)],
            close_label="إغلاق الخميس 31 ديسمبر", minutes=60, opens_at="5:30 م",
            news=[{"headline": "خبر <1>", "summary": "ملخص", "source": "Reuters", "url": "https://x.test/?a=1&b=2"}],
        )
        return opening_report(**{**data, **changes})

    def test_opening_report_shows_vix_dates_and_real_values_only(self):
        text = self._opening()
        for part in ("7,265.61 | 🔴 انخفاض 0.90%", "VIX:</b> 17.69 | 🔺 ارتفاع 5.17%", "قلق معتاد", "إغلاق الخميس 31 ديسمبر",
                     "أغلقت المؤشرات الثلاثة على انخفاض", "5:30 م بتوقيت الرياض", "خبر &lt;1&gt;", "a=1&amp;b=2"):
            self.assertIn(part, text)
        self.assertNotIn("البيتكوين:", text)
        self.assertNotIn("غير متوفر", text)
        self.assertLess(text.index("مؤشرات السوق"), text.index("مؤشر الخوف"))

    def test_opening_report_handles_missing_and_late_values(self):
        text = self._opening(vix=None, news=[], indices=[
            {"label": "داو جونز", "price": 49962.51, "change_pct": None, "note": "رقم داو جونز: إغلاق الأربعاء 30 ديسمبر"}])
        self.assertIn("⚠️ رقم داو جونز: إغلاق الأربعاء 30 ديسمبر", text)
        self.assertNotIn("الخلاصة", text)
        self.assertNotIn("مؤشر الخوف", text)
        self.assertIn("لا يوجد خبر موثوق", text)

    def test_opening_report_stays_within_the_telegram_limit(self):
        item = {"headline": "&" * 400, "summary": "&" * 900, "source": "S", "url": "https://x.test"}
        self.assertLess(len(self._opening(news=[item] * 3)), 4000)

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
        self.assertIn("أقوى ما اجتاز شروط الرادار", block)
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
