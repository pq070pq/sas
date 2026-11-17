import asyncio
import unittest
from unittest.mock import patch

from app import scanner


class RadarDiscoveryDiagnosticsTests(unittest.TestCase):
    def test_provider_exception_is_preserved_when_other_sources_are_empty(self):
        async def fail(*args, **kwargs):
            raise RuntimeError("provider unavailable")

        async def empty(*args, **kwargs):
            return []

        with (
            patch("app.scanner._discover_us_exchanges", side_effect=fail),
            patch("app.scanner._discover_openterminal", side_effect=empty),
            patch("app.scanner._discover_twelvedata", side_effect=empty),
            patch("app.scanner._discover_panwatch", side_effect=empty),
            patch("app.scanner._discover_licensed_market_data", side_effect=empty),
            patch("app.scanner.discover_tradingview_mcp", side_effect=empty),
        ):
            candidates = asyncio.run(scanner.discover_low_price_stocks())

        self.assertEqual(candidates, [])
        diagnostics = scanner._last_discovery_diagnostics
        self.assertEqual(diagnostics["merged_candidates"], 0)
        self.assertIn("nasdaq", diagnostics["source_errors"])
        self.assertEqual(diagnostics["source_errors"]["nasdaq"], "RuntimeError")
        self.assertEqual(diagnostics["accepted_candidates"], 0)

    def test_healthy_empty_sources_are_not_reported_as_provider_errors(self):
        async def empty(*args, **kwargs):
            return []

        with (
            patch("app.scanner._discover_us_exchanges", side_effect=empty),
            patch("app.scanner._discover_openterminal", side_effect=empty),
            patch("app.scanner._discover_twelvedata", side_effect=empty),
            patch("app.scanner._discover_panwatch", side_effect=empty),
            patch("app.scanner._discover_licensed_market_data", side_effect=empty),
            patch("app.scanner.discover_tradingview_mcp", side_effect=empty),
        ):
            candidates = asyncio.run(scanner.discover_low_price_stocks())

        self.assertEqual(candidates, [])
        self.assertEqual(scanner._last_discovery_diagnostics["source_errors"], {})


if __name__ == "__main__":
    unittest.main()
