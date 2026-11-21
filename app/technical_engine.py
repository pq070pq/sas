"""Pure, deterministic technical indicators for SAS PRO.

This module consumes observed OHLCV candles only. It performs no network,
database, UI, or broker operations and never creates trade entries or targets.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Iterable


ENGINE_VERSION = "sas-technical-v1"


def _value(row: dict, *keys: str, default: float | None = None) -> float | None:
    for key in keys:
        raw = row.get(key)
        try:
            number = float(raw)
            if isfinite(number):
                return number
        except (TypeError, ValueError):
            continue
    return default


def normalize_candles(candles: Iterable[dict]) -> list[dict]:
    """Normalize valid OHLCV records; malformed bars are discarded."""
    result = []
    for item in candles or []:
        if not isinstance(item, dict):
            continue
        op = _value(item, "open", "o")
        high = _value(item, "high", "h")
        low = _value(item, "low", "l")
        close = _value(item, "close", "c")
        volume = _value(item, "volume", "vol", "v", default=0.0)
        if None in (op, high, low, close) or min(op, high, low, close) <= 0:
            continue
        if high < max(op, close) or low > min(op, close) or high < low:
            continue
        result.append({
            "datetime": str(item.get("datetime") or item.get("date") or ""),
            "open": op, "high": high, "low": low, "close": close,
            "volume": max(0.0, volume or 0.0),
        })
    return result


def ema(values: Iterable[float], period: int) -> list[float | None]:
    values = [float(x) for x in values]
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    alpha = 2.0 / (period + 1.0)
    previous = seed
    for index in range(period, len(values)):
        previous = alpha * values[index] + (1.0 - alpha) * previous
        out[index] = previous
    return out


def sma(values: Iterable[float], period: int) -> list[float | None]:
    values = [float(x) for x in values]
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[float | None] = [None] * len(values)
    rolling = 0.0
    for index, value in enumerate(values):
        rolling += value
        if index >= period:
            rolling -= values[index - period]
        if index >= period - 1:
            out[index] = rolling / period
    return out


def rsi(values: Iterable[float], period: int = 14) -> list[float | None]:
    values = [float(x) for x in values]
    out: list[float | None] = [None] * len(values)
    if period < 1 or len(values) <= period:
        return out
    gains, losses = [], []
    for previous, current in zip(values, values[1:]):
        change = current - previous
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def reading(gain: float, loss: float) -> float:
        if loss == 0:
            return 100.0 if gain > 0 else 50.0
        if gain == 0:
            return 0.0
        return 100.0 - 100.0 / (1.0 + gain / loss)

    out[period] = reading(avg_gain, avg_loss)
    for index in range(period + 1, len(values)):
        change_index = index - 1
        avg_gain = (avg_gain * (period - 1) + gains[change_index]) / period
        avg_loss = (avg_loss * (period - 1) + losses[change_index]) / period
        out[index] = reading(avg_gain, avg_loss)
    return out


def true_range(candles: Iterable[dict]) -> list[float]:
    rows = normalize_candles(candles)
    result = []
    previous_close = None
    for row in rows:
        high, low, close = row["high"], row["low"], row["close"]
        result.append(max(high - low, abs(high - previous_close), abs(low - previous_close))
                      if previous_close is not None else high - low)
        previous_close = close
    return result


def atr(candles: Iterable[dict], period: int = 14) -> list[float | None]:
    rows = normalize_candles(candles)
    ranges = true_range(rows)
    out: list[float | None] = [None] * len(ranges)
    if period < 1 or len(ranges) < period:
        return out
    previous = sum(ranges[:period]) / period
    out[period - 1] = previous
    for index in range(period, len(ranges)):
        previous = (previous * (period - 1) + ranges[index]) / period
        out[index] = previous
    return out


def macd(values: Iterable[float], fast: int = 12, slow: int = 26, signal: int = 9) -> dict:
    values = [float(x) for x in values]
    if fast >= slow:
        raise ValueError("fast period must be less than slow period")
    fast_line, slow_line = ema(values, fast), ema(values, slow)
    line = [None if a is None or b is None else a - b for a, b in zip(fast_line, slow_line)]
    valid = [x for x in line if x is not None]
    signal_valid = ema(valid, signal)
    signal_line: list[float | None] = [None] * len(line)
    cursor = 0
    for index, value in enumerate(line):
        if value is not None:
            signal_line[index] = signal_valid[cursor]
            cursor += 1
    histogram = [
        None if a is None or b is None else a - b
        for a, b in zip(line, signal_line)
    ]
    return {"macd": line, "signal": signal_line, "histogram": histogram}


def adx(candles: Iterable[dict], period: int = 14) -> dict:
    rows = normalize_candles(candles)
    size = len(rows)
    empty = {"adx": [None] * size, "plus_di": [None] * size, "minus_di": [None] * size}
    if period < 1 or size <= period:
        return empty
    tr, plus_dm, minus_dm = [], [], []
    for index, row in enumerate(rows):
        if index == 0:
            tr.append(row["high"] - row["low"])
            plus_dm.append(0.0)
            minus_dm.append(0.0)
            continue
        prev = rows[index - 1]
        up = row["high"] - prev["high"]
        down = prev["low"] - row["low"]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
        tr.append(max(row["high"] - row["low"],
                      abs(row["high"] - prev["close"]),
                      abs(row["low"] - prev["close"])))
    sm_tr = sum(tr[1:period + 1])
    sm_plus = sum(plus_dm[1:period + 1])
    sm_minus = sum(minus_dm[1:period + 1])
    dx_values: list[tuple[int, float]] = []
    plus_line, minus_line, adx_line = [None] * size, [None] * size, [None] * size
    for index in range(period, size):
        if index > period:
            sm_tr = sm_tr - sm_tr / period + tr[index]
            sm_plus = sm_plus - sm_plus / period + plus_dm[index]
            sm_minus = sm_minus - sm_minus / period + minus_dm[index]
        if sm_tr <= 0:
            continue
        pdi, mdi = 100 * sm_plus / sm_tr, 100 * sm_minus / sm_tr
        plus_line[index], minus_line[index] = pdi, mdi
        denom = pdi + mdi
        dx_values.append((index, 100 * abs(pdi - mdi) / denom if denom else 0.0))
    if len(dx_values) >= period:
        first_index = dx_values[period - 1][0]
        current = sum(x[1] for x in dx_values[:period]) / period
        adx_line[first_index] = current
        for index, dx in dx_values[period:]:
            current = (current * (period - 1) + dx) / period
            adx_line[index] = current
    return {"adx": adx_line, "plus_di": plus_line, "minus_di": minus_line}


def bollinger(values: Iterable[float], period: int = 20, deviations: float = 2.0) -> dict:
    values = [float(x) for x in values]
    middle = sma(values, period)
    upper, lower = [None] * len(values), [None] * len(values)
    for index, mean in enumerate(middle):
        if mean is None:
            continue
        window = values[index - period + 1:index + 1]
        variance = sum((x - mean) ** 2 for x in window) / period
        width = deviations * variance ** 0.5
        upper[index], lower[index] = mean + width, mean - width
    return {"middle": middle, "upper": upper, "lower": lower}


def supertrend(candles: Iterable[dict], period: int = 10, multiplier: float = 3.0) -> dict:
    rows = normalize_candles(candles)
    ranges = atr(rows, period)
    size = len(rows)
    line: list[float | None] = [None] * size
    direction: list[str | None] = [None] * size
    final_upper: float | None = None
    final_lower: float | None = None
    current_direction: str | None = None
    for index, row in enumerate(rows):
        current_atr = ranges[index]
        if current_atr is None:
            continue
        midpoint = (row["high"] + row["low"]) / 2
        basic_upper = midpoint + multiplier * current_atr
        basic_lower = midpoint - multiplier * current_atr
        if final_upper is None or final_lower is None:
            final_upper, final_lower = basic_upper, basic_lower
            current_direction = "bullish" if row["close"] >= midpoint else "bearish"
        else:
            previous_close = rows[index - 1]["close"]
            final_upper = basic_upper if basic_upper < final_upper or previous_close > final_upper else final_upper
            final_lower = basic_lower if basic_lower > final_lower or previous_close < final_lower else final_lower
            if current_direction == "bearish" and row["close"] > final_upper:
                current_direction = "bullish"
            elif current_direction == "bullish" and row["close"] < final_lower:
                current_direction = "bearish"
        line[index] = final_lower if current_direction == "bullish" else final_upper
        direction[index] = current_direction
    return {"value": line, "direction": direction}


def fibonacci_levels(candles: Iterable[dict], lookback: int = 60) -> dict:
    """Retracement levels from the observed lookback high/low, not a forecast."""
    rows = normalize_candles(candles)[-max(2, int(lookback)):]
    if len(rows) < 2:
        return {"available": False, "reason": "بيانات شموع غير كافية", "levels": {}}
    high_row = max(rows, key=lambda row: row["high"])
    low_row = min(rows, key=lambda row: row["low"])
    high, low = high_row["high"], low_row["low"]
    span = high - low
    if span <= 0:
        return {"available": False, "reason": "نطاق سعري غير صالح", "levels": {}}
    # Both directions are returned because swing direction needs a confirmed pivot sequence.
    return {
        "available": True,
        "high": high, "low": low,
        "levels_from_high": {
            "23.6": high - span * 0.236,
            "38.2": high - span * 0.382,
            "50.0": high - span * 0.5,
            "61.8": high - span * 0.618,
            "78.6": high - span * 0.786,
        },
        "levels_from_low": {
            "23.6": low + span * 0.236,
            "38.2": low + span * 0.382,
            "50.0": low + span * 0.5,
            "61.8": low + span * 0.618,
            "78.6": low + span * 0.786,
        },
    }


def pivot_points(previous_candle: dict) -> dict:
    rows = normalize_candles([previous_candle])
    if not rows:
        return {"available": False, "levels": {}}
    row = rows[0]
    pivot = (row["high"] + row["low"] + row["close"]) / 3
    return {
        "available": True,
        "levels": {
            "pivot": pivot,
            "r1": 2 * pivot - row["low"],
            "s1": 2 * pivot - row["high"],
            "r2": pivot + row["high"] - row["low"],
            "s2": pivot - row["high"] + row["low"],
            "r3": row["high"] + 2 * (pivot - row["low"]),
            "s3": row["low"] - 2 * (row["high"] - pivot),
        },
    }


def volume_profile(candles: Iterable[dict], bins: int = 24) -> dict:
    """Approximate volume-at-price using each candle's typical price.

    This is a bar-level approximation, not exchange tick/order-book data.
    """
    rows = normalize_candles(candles)
    bins = max(4, min(int(bins), 100))
    if not rows or sum(row["volume"] for row in rows) <= 0:
        return {"available": False, "reason": "بيانات حجم تداول غير متاحة", "bins": []}
    low = min(row["low"] for row in rows)
    high = max(row["high"] for row in rows)
    if high <= low:
        return {"available": False, "reason": "نطاق سعري غير صالح", "bins": []}
    width = (high - low) / bins
    amounts = [0.0] * bins
    for row in rows:
        typical = (row["high"] + row["low"] + row["close"]) / 3
        index = min(bins - 1, max(0, int((typical - low) / width)))
        amounts[index] += row["volume"]
    total = sum(amounts)
    poc_index = max(range(bins), key=lambda index: amounts[index])
    # Expand from POC toward the larger adjacent volume until 70% value area is covered.
    left = right = poc_index
    covered = amounts[poc_index]
    while covered < total * 0.70 and (left > 0 or right < bins - 1):
        left_volume = amounts[left - 1] if left > 0 else -1
        right_volume = amounts[right + 1] if right < bins - 1 else -1
        if right_volume > left_volume:
            right += 1
            covered += amounts[right]
        else:
            left -= 1
            covered += amounts[left]
    levels = [
        {"low": low + index * width, "high": low + (index + 1) * width,
         "volume": amount, "share_pct": amount / total * 100}
        for index, amount in enumerate(amounts)
    ]
    return {
        "available": True, "method": "typical_price_bar_approximation",
        "poc": (low + (poc_index + 0.5) * width),
        "vah": low + (right + 1) * width,
        "val": low + left * width,
        "total_volume": total, "bins": levels,
    }


def analyze(candles: Iterable[dict]) -> dict:
    """Return latest available technical evidence with source-independent calculations."""
    rows = normalize_candles(candles)
    if not rows:
        return {"engine_version": ENGINE_VERSION, "available": False,
                "reason": "لا توجد بيانات شموع صالحة"}
    closes = [row["close"] for row in rows]
    latest = len(rows) - 1
    ema20, ema50, ema200 = ema(closes, 20), ema(closes, 50), ema(closes, 200)
    rsi14 = rsi(closes, 14)
    macd_data = macd(closes)
    atr14 = atr(rows, 14)
    adx_data = adx(rows, 14)
    bands = bollinger(closes, 20)
    trend = supertrend(rows)
    def last(series):
        return series[-1] if series else None
    current = closes[-1]
    return {
        "engine_version": ENGINE_VERSION, "available": True,
        "candle_count": len(rows), "last_candle_time": rows[-1]["datetime"] or None,
        "close": current,
        "ema20": last(ema20), "ema50": last(ema50), "ema200": last(ema200),
        "rsi14": last(rsi14), "macd": last(macd_data["macd"]),
        "macd_signal": last(macd_data["signal"]),
        "macd_histogram": last(macd_data["histogram"]),
        "atr14": last(atr14), "adx14": last(adx_data["adx"]),
        "plus_di14": last(adx_data["plus_di"]), "minus_di14": last(adx_data["minus_di"]),
        "bollinger": {"upper": last(bands["upper"]), "middle": last(bands["middle"]),
                      "lower": last(bands["lower"])},
        "supertrend": {"value": last(trend["value"]), "direction": last(trend["direction"])},
        "fibonacci": fibonacci_levels(rows),
        "pivot": pivot_points(rows[-2]) if len(rows) >= 2 else {"available": False, "levels": {}},
        "volume_profile": volume_profile(rows),
        "trend_alignment": (
            "bullish" if last(ema20) is not None and last(ema50) is not None
            and current > last(ema20) > last(ema50)
            else "bearish" if last(ema20) is not None and last(ema50) is not None
            and current < last(ema20) < last(ema50)
            else "mixed"
        ),
    }
