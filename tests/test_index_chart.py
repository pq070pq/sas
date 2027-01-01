import unittest
from unittest.mock import AsyncMock, patch

from app import index_chart


class IndexChartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        index_chart._daily_cache.clear()
        index_chart._daily_locks.clear()

    async def test_bars_are_sorted_and_invalid_values_dropped(self):
        payload = {"points": [{"t": 1798727400, "c": 24493.17}, {"t": 1798641000, "c": 24729.82}, {"t": 1798554600, "c": None}, {"t": 0, "c": 5}]}
        xaus = AsyncMock(return_value=payload)
        with patch.object(index_chart, "_xaus_json", xaus):
            result = await index_chart.index_history("IXIC", "month")
            await index_chart.index_history("IXIC", "week")
        self.assertEqual(result["points"], [[1798641000, 24729.82], [1798727400, 24493.17]])
        self.assertFalse(result["intraday"])
        self.assertEqual(xaus.call_args.args[1]["interval"], "30m")

    async def test_gold_range_is_cut_from_the_spot_archive(self):
        payload = {"points": [{"d": "2026-11-01", "c": 3600}, {"d": "2026-12-30", "c": 3525.61}, {"d": "2026-12-31", "c": 3571.55}]}
        with patch.object(index_chart, "_xaus_json", AsyncMock(return_value=payload)):
            self.assertEqual(len((await index_chart.index_history("XAU/USD", "week"))["points"]), 2)
            self.assertEqual(len((await index_chart.index_history("XAU/USD", "quarter"))["points"]), 3)

    async def test_vix_falls_back_and_one_series_serves_every_range(self):
        points = [[1798588800, 16.82], [1798675200, 17.69]]
        fmp, fred = AsyncMock(side_effect=RuntimeError), AsyncMock(return_value=points)
        with patch.multiple(index_chart, _fmp_daily=fmp, _fred_vix=fred):
            for span in index_chart.RANGES:
                result = await index_chart.index_history("VIX", span)
                self.assertEqual(result["points"], points)
        self.assertEqual(fred.await_count, 1)

    async def test_missing_data_stays_empty(self):
        with patch.object(index_chart, "_fmp_daily", AsyncMock(return_value=[])), \
                patch.object(index_chart, "_xaus_json", AsyncMock(return_value=None)):
            for symbol in ("DJI", "SPX", "XAU/USD"):
                result = await index_chart.index_history(symbol, "month")
                self.assertEqual((result["points"], result["source"]), ([], None))


if __name__ == "__main__":
    unittest.main()
