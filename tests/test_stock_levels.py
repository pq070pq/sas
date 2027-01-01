import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app import panwatch


def candle(high, low, close):
    return {"high": high, "low": low, "close": close, "volume": 1000}


def history():
    """Flat around 10 with swing highs at 12, 11 and swing lows at 9, 8."""
    rows = [candle(10.1, 9.9, 10.0) for _ in range(40)]
    rows[6] = candle(12.0, 9.9, 10.0)
    rows[14] = candle(11.0, 9.9, 10.0)
    rows[22] = candle(10.1, 9.0, 10.0)
    rows[30] = candle(10.1, 8.0, 10.0)
    return {"candles": rows}


class StockLevelsTests(unittest.TestCase):
    def setUp(self):
        panwatch._targets_cache.clear()
        panwatch._targets_inflight.clear()

    def test_levels_come_from_observed_swings_nearest_first(self):
        with patch.object(panwatch, "ohlcv", AsyncMock(return_value=history())):
            data = asyncio.run(panwatch.technical_targets("TEST"))
        self.assertEqual(data["support_levels"][-2:], [9.0, 8.0])
        self.assertEqual(data["resistance_levels"][-2:], [11.0, 12.0])
        self.assertTrue(all(x < data["price"] for x in data["support_levels"]))
        self.assertTrue(all(x > data["price"] for x in data["resistance_levels"]))
        self.assertEqual(data["exit"], data["support_levels"][0])

    def test_short_history_has_no_levels(self):
        with patch.object(panwatch, "ohlcv", AsyncMock(return_value={"candles": history()["candles"][:10]})):
            data = asyncio.run(panwatch.technical_targets("TEST"))
        self.assertEqual(data["status"], "insufficient_data")
        self.assertNotIn("support_levels", data)

    def test_levels_and_analysis_share_one_fetch_and_cannot_corrupt_each_other(self):
        async def slow(*_, **__):
            await asyncio.sleep(0.02)
            return history()

        async def run():
            mock = AsyncMock(side_effect=slow)
            with patch.object(panwatch, "ohlcv", mock):
                first, second = await asyncio.gather(
                    panwatch.shared_technical_targets("test"), panwatch.shared_technical_targets("TEST"))
                first["targets"].append(999)
                third = await panwatch.shared_technical_targets("TEST")
            return mock.await_count, second, third

        calls, second, third = asyncio.run(run())
        self.assertEqual(calls, 1)
        self.assertNotIn(999, second["targets"])
        self.assertNotIn(999, third["targets"])

    def test_cancelled_caller_does_not_cancel_the_other(self):
        async def slow(*_, **__):
            await asyncio.sleep(0.03)
            return history()

        async def run():
            with patch.object(panwatch, "ohlcv", AsyncMock(side_effect=slow)):
                leaving = asyncio.create_task(panwatch.shared_technical_targets("TEST"))
                staying = asyncio.create_task(panwatch.shared_technical_targets("TEST"))
                await asyncio.sleep(0.01)
                leaving.cancel()
                return await staying

        self.assertEqual(asyncio.run(run())["status"], "ok")

    def test_failed_lookup_is_not_cached(self):
        with patch.object(panwatch, "ohlcv", AsyncMock(return_value={"candles": []})):
            asyncio.run(panwatch.shared_technical_targets("TEST"))
        self.assertEqual(panwatch._targets_cache, {})


if __name__ == "__main__":
    unittest.main()
