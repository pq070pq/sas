import unittest

from app.technical_engine import (
    ENGINE_VERSION,
    adx,
    analyze,
    atr,
    ema,
    fibonacci_levels,
    macd,
    normalize_candles,
    pivot_points,
    rsi,
    sma,
    supertrend,
    volume_profile,
)


def sample_candles(count=240):
    rows = []
    price = 2.0
    for index in range(count):
        # Deterministic rising series with small oscillation and real positive volume.
        close = price + 0.012 + (0.004 if index % 3 else -0.002)
        rows.append({
            "datetime": f"2026-01-{(index % 28) + 1:02d}",
            "open": price,
            "high": max(price, close) + 0.01,
            "low": min(price, close) - 0.01,
            "close": close,
            "volume": 100_000 + index * 100,
        })
        price = close
    return rows


class TechnicalEngineTests(unittest.TestCase):
    def test_ema_and_sma_return_none_until_warmed_up(self):
        self.assertEqual(ema([1, 2, 3, 4], 3), [None, None, 2.0, 3.0])
        self.assertEqual(sma([1, 2, 3, 4], 3), [None, None, 2.0, 3.0])

    def test_rsi_is_bounded_and_handles_one_way_market(self):
        result = rsi(list(range(1, 20)), 14)
        self.assertIsNone(result[13])
        self.assertEqual(result[14], 100.0)
        self.assertTrue(all(value is None or 0 <= value <= 100 for value in result))

    def test_macd_and_atr_are_aligned_to_candle_count(self):
        rows = sample_candles(80)
        result = macd([row["close"] for row in rows])
        self.assertEqual(len(result["macd"]), len(rows))
        self.assertIsNotNone(result["histogram"][-1])
        self.assertEqual(len(atr(rows, 14)), len(rows))

    def test_adx_and_supertrend_are_bounded_and_aligned(self):
        rows = sample_candles(100)
        result = adx(rows, 14)
        self.assertEqual(len(result["adx"]), len(rows))
        self.assertIsNotNone(result["adx"][-1])
        self.assertTrue(0 <= result["adx"][-1] <= 100)
        trend = supertrend(rows)
        self.assertEqual(len(trend["direction"]), len(rows))
        self.assertIn(trend["direction"][-1], {"bullish", "bearish"})

    def test_fibonacci_pivot_and_volume_profile_use_observed_data(self):
        rows = sample_candles(80)
        fib = fibonacci_levels(rows)
        self.assertTrue(fib["available"])
        self.assertIn("61.8", fib["levels_from_high"])
        pivot = pivot_points(rows[-1])
        self.assertTrue(pivot["available"])
        self.assertIn("r1", pivot["levels"])
        profile = volume_profile(rows)
        self.assertTrue(profile["available"])
        self.assertGreater(profile["total_volume"], 0)
        self.assertGreaterEqual(profile["vah"], profile["val"])
        self.assertEqual(profile["method"], "typical_price_bar_approximation")

    def test_analyze_is_deterministic_and_does_not_invent_trade_levels(self):
        rows = sample_candles(240)
        result = analyze(rows)
        self.assertEqual(result["engine_version"], ENGINE_VERSION)
        self.assertTrue(result["available"])
        self.assertEqual(result, analyze(rows))
        self.assertNotIn("entry", result)
        self.assertNotIn("stop", result)
        self.assertNotIn("target", result)

    def test_invalid_candles_are_discarded_without_mutating_input(self):
        original = [
            {"open": 1, "high": 1.2, "low": 0.9, "close": 1.1, "volume": 10},
            {"open": 2, "high": 1, "low": 3, "close": 2, "volume": 10},
        ]
        snapshot = [dict(row) for row in original]
        self.assertEqual(len(normalize_candles(original)), 1)
        self.assertEqual(original, snapshot)
        self.assertFalse(analyze([original[1]])["available"])


if __name__ == "__main__":
    unittest.main()
