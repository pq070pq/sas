import unittest

from app.short_squeeze_intelligence import (
    FEATURE_FLAG,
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

    def test_symbol_is_required(self):
        with self.assertRaises(ValueError):
            build_snapshot_contract(symbol="  ")


if __name__ == "__main__":
    unittest.main()
