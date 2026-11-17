import unittest
from unittest.mock import AsyncMock, patch

from app import scanner, scheduler


class _FakeAsyncClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class SpeculativeRadarWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_finviz_candidates_are_loaded_from_the_dedicated_source(self):
        expected = [{
            "symbol": "ABCD",
            "price": 1.25,
            "volume": 900000,
            "finviz_speculative": True,
        }]
        with (
            patch("app.scanner.httpx.AsyncClient", return_value=_FakeAsyncClient()),
            patch("app.scanner._discover_finviz_speculative", new=AsyncMock(return_value=expected)),
        ):
            rows = await scanner.discover_finviz_speculative_candidates()

        self.assertEqual(rows, expected)

    async def test_scheduler_runs_speculative_radar(self):
        with patch(
            "app.speculative_radar.speculative_radar_cycle",
            new=AsyncMock(return_value={"status": "completed", "sent": 1}),
        ) as run:
            result = await scheduler.run_speculative_radar_cycle()

        run.assert_awaited_once()
        self.assertEqual(result["sent"], 1)

    async def test_speculative_failure_does_not_escape_scheduler(self):
        with patch(
            "app.speculative_radar.speculative_radar_cycle",
            new=AsyncMock(side_effect=RuntimeError("provider unavailable")),
        ):
            result = await scheduler.run_speculative_radar_cycle()

        self.assertEqual(result["status"], "failed")
