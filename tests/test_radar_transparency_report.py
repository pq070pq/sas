import unittest

from app.main import build_report


class RadarTransparencyReportTests(unittest.TestCase):
    def test_report_matches_compact_momentum_only_format(self):
        report = build_report(
            "JEM",
            {"price": 4.25, "change_pct": 6.4, "source": "hidden provider"},
            {
                "intraday": {"rvol": 2.3, "buy_pressure": 68, "volume_acceleration": 1.8},
                "radar_checks": {"liquidity": True, "advanced_confirmation": False},
            },
            {"radar_type": "technical_breakout"},
        )
        self.assertIn("SAS PRO | رصد حركة زخم الأسهم", report)
        self.assertIn("السهم: <b>JEM</b>", report)
        self.assertIn("السعر الحالي: $4.25", report)
        self.assertIn("التغير: +6.40%", report)
        self.assertIn("الحجم النسبي: 2.30×", report)
        self.assertIn("ضغط الشراء: 68%", report)
        self.assertIn("تسارع التداول: 1.80×", report)
        self.assertIn("نوع الحركة: اختراق", report)
        self.assertIn("السيولة: داعمة", report)
        self.assertIn("التأكيد الفني: غير مكتمل", report)
        self.assertIn("لا يعد توصية شراء أو بيع", report)
        self.assertNotIn("hidden provider", report)
        self.assertNotIn("هدف", report)
        self.assertNotIn("وقف", report)



if __name__ == "__main__":
    unittest.main()
