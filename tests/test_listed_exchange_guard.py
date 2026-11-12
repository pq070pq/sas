import unittest

from app.scanner import _is_allowed_exchange, _normalize_exchange


class ListedExchangeGuardTests(unittest.TestCase):
    def test_accepts_only_supported_listed_venues(self):
        for exchange in ("NASDAQ", "NMS", "NGM", "NCM", "XNAS", "NYSE", "NYQ", "NYS", "XNYS", "AMEX", "ASE", "XASE"):
            with self.subTest(exchange=exchange):
                self.assertTrue(_is_allowed_exchange({"exchange": exchange}))

    def test_rejects_aggregate_unknown_and_otc_venues(self):
        for exchange in ("US", "", None, "UNKNOWN", "OTC", "OTCQB", "OTCQX", "PINK"):
            with self.subTest(exchange=exchange):
                self.assertFalse(_is_allowed_exchange({"exchange": exchange}))

    def test_mic_code_is_supported_when_exchange_field_is_missing(self):
        self.assertTrue(_is_allowed_exchange({"mic_code": "XNAS"}))
        self.assertTrue(_is_allowed_exchange({"mic_code": "XNYS"}))


if __name__ == "__main__":
    unittest.main()
