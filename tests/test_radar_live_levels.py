import unittest
from unittest.mock import patch

from app.radar_targets import validate_bullish_plan
from app.jobs import _radar_channel_gate


class LiveRadarTargetValidationTests(unittest.TestCase):
    def test_wit_stale_close_target_is_rejected_against_live_entry(self):
        # The old daily close (2.165) is not a valid entry when the live quote is 2.22.
        result = validate_bullish_plan(2.22, [2.19], 2.165)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "target_not_above_entry")

    def test_valid_targets_must_be_above_live_entry_and_in_order(self):
        result = validate_bullish_plan(2.22, [2.30, 2.45, 2.60], 2.15)
        self.assertTrue(result["valid"])
        self.assertEqual(result["targets"], [2.30, 2.45, 2.60])

    def test_rejects_descending_or_duplicate_targets(self):
        result = validate_bullish_plan(2.22, [2.40, 2.35], 2.15)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "targets_not_strictly_increasing")

    def test_rejects_stop_at_or_above_live_entry(self):
        result = validate_bullish_plan(2.22, [2.30], 2.22)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "stop_not_below_entry")

    def test_rejects_missing_targets(self):
        result = validate_bullish_plan(2.22, [], 2.15)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "missing_targets")

    @patch("app.jobs.is_fresh_quote_timestamp", return_value=True)
    def test_publication_gate_rejects_target_already_below_live_quote(self, _fresh):
        row = {
            "volume": 1_000_000,
            "targets": {"targets": [2.19], "exit": 2.165},
            "classification": {
                "opportunity_status": "confirmed",
                "confirmation_ready": True,
            },
        }
        quote = {
            "price": 2.22,
            "session_volume": 1_000_000,
            "source": "Twelve Data",
            "datetime": "2026-11-27T17:00:00+00:00",
        }
        passed, reason = _radar_channel_gate({"session": "regular"}, row, quote)
        self.assertFalse(passed)
        self.assertIn("target_not_above_entry", reason)

    @patch("app.jobs.is_fresh_quote_timestamp", return_value=True)
    def test_publication_gate_never_falls_back_to_discovery_price(self, _fresh):
        row = {
            "price": 2.22,
            "live_price": 2.22,
            "volume": 1_000_000,
            "targets": {"targets": [2.30], "exit": 2.15},
            "classification": {
                "opportunity_status": "confirmed",
                "confirmation_ready": True,
            },
        }
        quote = {
            "price": 0,
            "session_volume": 1_000_000,
            "source": "Twelve Data",
            "datetime": "2026-11-27T17:00:00+00:00",
        }
        passed, reason = _radar_channel_gate({"session": "regular"}, row, quote)
        self.assertFalse(passed)
        self.assertIn("السعر/الحجم الحي", reason)

    @patch("app.jobs.is_fresh_quote_timestamp", return_value=True)
    def test_publication_gate_rejects_missing_stop(self, _fresh):
        row = {
            "volume": 1_000_000,
            "targets": {"targets": [2.30]},
            "classification": {
                "opportunity_status": "confirmed",
                "confirmation_ready": True,
            },
        }
        quote = {
            "price": 2.22,
            "session_volume": 1_000_000,
            "source": "Twelve Data",
            "datetime": "2026-11-27T17:00:00+00:00",
        }
        passed, reason = _radar_channel_gate({"session": "regular"}, row, quote)
        self.assertFalse(passed)
        self.assertIn("الوقف", reason)


if __name__ == "__main__":
    unittest.main()
