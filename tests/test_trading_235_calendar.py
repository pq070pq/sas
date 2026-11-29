from datetime import datetime
from zoneinfo import ZoneInfo
import unittest

from app.market_calendar import market_status

ET = ZoneInfo("America/New_York")


class Trading235CalendarTests(unittest.TestCase):
    def status(self, year, month, day, hour, minute=0):
        return market_status(datetime(year, month, day, hour, minute, tzinfo=ET))

    def test_overnight_opens_on_sunday_december_6(self):
        result = self.status(2026, 12, 6, 21, 5)
        self.assertEqual(result["session"], "night")
        self.assertEqual(result["night_session_et"], "21:00–03:55")
        self.assertTrue(result["broker_dependent"])

    def test_overnight_continues_after_midnight(self):
        self.assertEqual(self.status(2026, 12, 7, 2, 0)["session"], "night")

    def test_night_session_ends_before_premarket(self):
        self.assertEqual(self.status(2026, 12, 7, 3, 54)["session"], "night")
        self.assertEqual(self.status(2026, 12, 7, 3, 55)["session"], "session_transition")
        self.assertEqual(self.status(2026, 12, 7, 4, 0)["session"], "premarket")

    def test_daily_maintenance_pause(self):
        result = self.status(2026, 12, 7, 20, 30)
        self.assertEqual(result["session"], "maintenance")
        self.assertFalse(result["radar_active"])

    def test_friday_night_is_not_a_trading_session(self):
        self.assertEqual(self.status(2026, 12, 11, 21, 30)["session"], "overnight")

    def test_dst_is_converted_by_new_york_timezone(self):
        winter = self.status(2026, 12, 7, 21, 30)
        summer = self.status(2027, 6, 7, 21, 30)
        self.assertEqual(winter["night_open_riyadh"], "05:00")
        self.assertEqual(summer["night_open_riyadh"], "04:00")

    def test_launch_date_does_not_activate_new_session_early(self):
        result = self.status(2026, 12, 4, 21, 30)
        self.assertNotEqual(result.get("reason"), "Nasdaq 23/5 overnight session")


if __name__ == "__main__":
    unittest.main()
