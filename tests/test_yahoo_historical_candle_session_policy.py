import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from app.scanner import _yahoo_ohlcv_allowed_for_session


class YahooHistoricalCandleSessionPolicyTests(unittest.TestCase):
    def test_allows_premarket_regular_and_afterhours(self):
        tz = ZoneInfo("America/New_York")
        cases = (
            datetime(2026, 11, 9, 8, 0, tzinfo=tz),
            datetime(2026, 11, 9, 11, 0, tzinfo=tz),
            datetime(2026, 11, 9, 17, 30, tzinfo=tz),
        )
        for now in cases:
            with self.subTest(now=now):
                self.assertTrue(_yahoo_ohlcv_allowed_for_session(now))

    def test_rejects_market_holiday_weekend_and_overnight(self):
        tz = ZoneInfo("America/New_York")
        cases = (
            datetime(2026, 11, 26, 11, 0, tzinfo=tz),  # Thanksgiving
            datetime(2026, 11, 7, 11, 0, tzinfo=tz),   # Saturday
            datetime(2026, 11, 9, 22, 0, tzinfo=tz),   # Overnight
        )
        for now in cases:
            with self.subTest(now=now):
                self.assertFalse(_yahoo_ohlcv_allowed_for_session(now))


if __name__ == "__main__":
    unittest.main()
