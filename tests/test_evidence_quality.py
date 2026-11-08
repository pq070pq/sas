import unittest
from datetime import datetime, timedelta, timezone

from app.evidence_quality import build_evidence_pack


class EvidenceQualityTests(unittest.TestCase):
    def test_missing_inputs_are_explicit_and_never_inferred(self):
        result = build_evidence_pack("TEST")
        self.assertEqual(result["symbol"], "TEST")
        self.assertEqual(result["blocks"]["quote"]["status"], "not_supplied_to_ai_layer")
        self.assertEqual(result["blocks"]["news"]["status"], "missing")
        self.assertEqual(result["overall_score"], 0)
        self.assertEqual(result["level"], "poor")

    def test_available_inputs_are_counted_without_creating_quote(self):
        recent = int(datetime.now(timezone.utc).timestamp())
        result = build_evidence_pack(
            "TEST",
            news=[{"headline": "Verified headline", "datetime": recent}],
            fundamentals={"revenue": 100},
            market={"rvol": 2.0},
            events={"earnings": "reported"},
        )
        self.assertEqual(result["blocks"]["news"]["status"], "available")
        self.assertEqual(result["blocks"]["fundamentals"]["status"], "available")
        self.assertEqual(result["blocks"]["momentum"]["status"], "available")
        self.assertEqual(result["blocks"]["corporate_events"]["status"], "available")
        self.assertEqual(result["blocks"]["quote"]["status"], "not_supplied_to_ai_layer")
        self.assertGreater(result["overall_score"], 0)

    def test_old_news_is_marked_stale(self):
        old = int((datetime.now(timezone.utc) - timedelta(days=5)).timestamp())
        result = build_evidence_pack("TEST", news=[{"headline": "Old", "datetime": old}])
        self.assertEqual(result["blocks"]["news"]["status"], "stale")
        self.assertIn("news", result["limitations"])

    def test_news_without_timestamp_is_not_claimed_fresh(self):
        result = build_evidence_pack("TEST", news=[{"headline": "No timestamp"}])
        self.assertEqual(result["blocks"]["news"]["status"], "available_timestamp_unknown")
        self.assertIn("news", result["limitations"])


if __name__ == "__main__":
    unittest.main()
