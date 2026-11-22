import unittest
from unittest.mock import patch

from app.short_squeeze_intelligence import (
    FEATURE_FLAG,
    fetch_existing_borrow_snapshot,
    fetch_fmp_float_snapshot,
    fetch_sec_submissions,
    finra_credentials_status,
    build_snapshot_contract,
    feature_enabled,
    value_state,
)


class ShortSqueezeIsolationTests(unittest.TestCase):
    def test_feature_flag_is_off_by_default(self):
        self.assertFalse(feature_enabled({}))
        self.assertFalse(feature_enabled({FEATURE_FLAG: "false"}))

    def test_feature_flag_requires_explicit_opt_in(self):
        for value in ("1", "true", "YES", "on"):
            self.assertTrue(feature_enabled({FEATURE_FLAG: value}))

    def test_zero_is_available_and_none_is_missing(self):
        self.assertEqual(value_state(0), "available")
        self.assertEqual(value_state(0.0), "available")
        self.assertEqual(value_state(None), "missing")
        self.assertEqual(value_state(""), "missing")

    def test_contract_keeps_borrow_availability_separate_from_short_interest(self):
        snapshot = build_snapshot_contract(
            symbol=" ntcl ",
            borrow={"borrow_fee_pct": 54.0, "available_shares": 0},
            short_interest={},
            float_data={"free_float_shares": 2_970_000},
        )
        fields = snapshot["fields"]
        self.assertEqual(snapshot["symbol"], "NTCL")
        self.assertEqual(fields["available_shares"], 0)
        self.assertIsNone(fields["short_interest_shares"])
        self.assertEqual(fields["free_float_shares"], 2_970_000)
        self.assertEqual(snapshot["field_states"]["available_shares"], "available")
        self.assertEqual(snapshot["field_states"]["short_interest_shares"], "missing")

    def test_scaffold_never_scores_or_generates_signals(self):
        snapshot = build_snapshot_contract(symbol="TEST")
        self.assertFalse(snapshot["scoring_enabled"])
        self.assertFalse(snapshot["signal_generation_enabled"])
        self.assertEqual(snapshot["mode"], "data_only")


    def test_borrow_adapter_is_disabled_by_default(self):
        async def fake_fetcher(symbol, exchange):
            return {}
        import asyncio
        with self.assertRaises(RuntimeError):
            asyncio.run(fetch_existing_borrow_snapshot("TEST", fetcher=fake_fetcher))

    def test_borrow_adapter_reuses_existing_payload_without_inventing_short_interest(self):
        import asyncio
        async def fake_fetcher(symbol, exchange):
            return {
                "symbol": symbol,
                "source": "ChartExchange / Interactive Brokers",
                "source_url": "https://example.test/borrow",
                "as_of": "2026-11-22",
                "latest": {
                    "updated_at": "2026-11-22",
                    "borrow_fee_pct": 54.0,
                    "available_shares": 0,
                    "rebate_pct": None,
                },
                "history": [{"updated_at": "2026-11-22", "borrow_fee_pct": 54.0}],
                "history_count": 1,
                "note": "الأسهم المتاحة ليست إجمالي مراكز البيع المكشوف.",
            }
        with patch.dict("os.environ", {FEATURE_FLAG: "1"}):
            result = asyncio.run(fetch_existing_borrow_snapshot("TEST", fetcher=fake_fetcher))
        self.assertEqual(result["fields"]["borrow_fee_pct"], 54.0)
        self.assertEqual(result["fields"]["available_shares"], 0)
        self.assertIsNone(result["fields"]["short_interest_shares"])
        self.assertEqual(result["sources"]["borrow"]["name"], "ChartExchange / Interactive Brokers")
        self.assertEqual(len(result["borrow_history"]), 1)
        self.assertFalse(result["signal_generation_enabled"])


    def test_finra_credentials_are_reported_without_fake_access(self):
        status = finra_credentials_status({})
        self.assertEqual(status["status"], "credentials_required")
        self.assertFalse(status["endpoint_enabled"])
        configured = finra_credentials_status({
            "FINRA_CLIENT_ID": "client",
            "FINRA_CLIENT_SECRET": "secret",
        })
        self.assertEqual(configured["status"], "configured")
        self.assertFalse(configured["endpoint_enabled"])

    def test_fmp_float_adapter_requires_feature_flag(self):
        import asyncio
        with self.assertRaises(RuntimeError):
            asyncio.run(fetch_fmp_float_snapshot("TEST", api_key="key"))

    def test_sec_submissions_does_not_require_squeeze_feature_flag(self):
        import asyncio
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                asyncio.run(fetch_sec_submissions("not-a-cik", contact_email="dev@example.com"))

    def test_sec_cik_validation(self):
        import asyncio
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                asyncio.run(fetch_sec_submissions("not-a-cik", contact_email="dev@example.com"))

    def test_symbol_is_required(self):
        with self.assertRaises(ValueError):
            build_snapshot_contract(symbol="  ")


if __name__ == "__main__":
    unittest.main()
