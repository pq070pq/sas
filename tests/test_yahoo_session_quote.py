import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.market import _yahoo_session_quote


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _FakeClient:
    payload = None
    requests = 0

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, params=None, headers=None):
        type(self).requests += 1
        return _Response(type(self).payload)


class YahooSessionQuoteTests(unittest.IsolatedAsyncioTestCase):
    async def test_afterhours_uses_only_fresh_timestamped_one_minute_bar(self):
        now = datetime(2026, 11, 9, 17, 10, tzinfo=ZoneInfo("America/New_York"))
        stamp = int((now - timedelta(minutes=1)).timestamp())
        _FakeClient.requests = 0
        _FakeClient.payload = {
            "chart": {
                "result": [{
                    "timestamp": [stamp],
                    "indicators": {"quote": [{"close": [1.10], "volume": [125000]}]},
                    "meta": {"chartPreviousClose": 1.00},
                }],
                "error": None,
            }
        }
        with patch("app.market.httpx.AsyncClient", _FakeClient):
            result = await _yahoo_session_quote("TEST", "afterhours", now=now)

        self.assertIsNotNone(result)
        self.assertEqual(result["price"], 1.10)
        self.assertEqual(result["session_volume"], 125000)
        self.assertTrue(result["is_extended_hours"])
        self.assertEqual(result["source"], "Yahoo Finance Session 1m")
        self.assertEqual(_FakeClient.requests, 1)

    async def test_stale_bar_is_rejected(self):
        now = datetime(2026, 11, 9, 17, 10, tzinfo=ZoneInfo("America/New_York"))
        stamp = int((now - timedelta(minutes=20)).timestamp())
        _FakeClient.payload = {
            "chart": {
                "result": [{
                    "timestamp": [stamp],
                    "indicators": {"quote": [{"close": [1.10], "volume": [125000]}]},
                    "meta": {"chartPreviousClose": 1.00},
                }],
                "error": None,
            }
        }
        with patch("app.market.httpx.AsyncClient", _FakeClient):
            result = await _yahoo_session_quote("TEST", "afterhours", now=now)
        self.assertIsNone(result)

    async def test_holidays_and_overnight_never_call_yahoo(self):
        holiday = datetime(2026, 12, 25, 17, 10, tzinfo=ZoneInfo("America/New_York"))
        night = datetime(2026, 11, 9, 22, 10, tzinfo=ZoneInfo("America/New_York"))
        _FakeClient.requests = 0
        with patch("app.market.httpx.AsyncClient", _FakeClient):
            holiday_result = await _yahoo_session_quote("TEST", "afterhours", now=holiday)
            night_result = await _yahoo_session_quote("TEST", "night", now=night)
        self.assertIsNone(holiday_result)
        self.assertIsNone(night_result)
        self.assertEqual(_FakeClient.requests, 0)


if __name__ == "__main__":
    unittest.main()
