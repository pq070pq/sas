import asyncio
import csv
import io

# RADAR DIAGNOSTIC: deployment workflow runs a one-time live scan for this commit.
import httpx
import time
import logging
import math
import re

logger = logging.getLogger(__name__)
from .config import settings
from .panwatch import technical_targets, _stooq_ohlcv, ohlcv as shared_ohlcv
from .news import company_news, select_catalyst, score_catalyst, earnings_calendar_window
from .market import quote
from .perpequities_provider import get_equity_perpetuals
from .twelve_guard import call as twelve_call
from .smart_memory import SmartMemory
from .tradingview_mcp import discover_tradingview_mcp

# رادار SAS PRO:
# - السوق: NASDAQ + NYSE + AMEX
# - السعر: $0.30 - $6.00 (حدود المستخدم المعتمدة)
# - لا نعتمد على نسبة الارتفاع وحدها؛ نبحث عن حركة مؤكدة أو تجميع قابل للقياس.
# - Twelve Data ليس مصدر الرصد الأساسي ولا يُستهلك أثناء دورة الرادار.
# - استراتيجية SAS: السلوك، التداول، RVOL، الدعم/المقاومة والثبات.
MIN_PRICE = 0.30
MAX_PRICE = 6.00
MAX_RADAR_RESULTS = 30
MAX_SECTION_RESULTS = 15

# Symbols with cycle-by-cycle diagnostics while investigating radar visibility.
RADAR_DIAGNOSTIC_SYMBOLS = {"AEHL"}

# Latest discovery-stage health is carried into the scan result so provider
# outages cannot be misreported as a healthy scan with zero opportunities.
_last_discovery_diagnostics = {
    "source_counts": {}, "source_errors": {}, "merged_candidates": 0,
    "staged_candidates": 0, "accepted_candidates": 0,
}
MIN_DAILY_DOLLAR_VOLUME = 1_000_000.0
ALLOWED_EXCHANGES = {"NASDAQ", "NYSE", "AMEX"}

MOMENTUM_SMALL_MIN_GAIN = 10.0
MOMENTUM_SMALL_MIN_VOLUME = 500_000.0
MOMENTUM_LARGE_MIN_GAIN = 3.0
MOMENTUM_LARGE_MIN_MARKET_CAP = 1_000_000_000.0
MOMENTUM_RVOL_THRESHOLDS = {
    10: {"small": 0.50, "large": 0.25},
    11: {"small": 0.93, "large": 0.47},
    12: {"small": 1.26, "large": 0.63},
    13: {"small": 1.56, "large": 0.78},
    14: {"small": 1.86, "large": 0.93},
    15: {"small": 2.22, "large": 1.11},
    16: {"small": 3.00, "large": 1.50},
}

# Daily candles change slowly, so cache them between radar cycles.
_CANDLE_CACHE_TTL = 5400
_candle_cache = SmartMemory(_CANDLE_CACHE_TTL, max_items=96)
_panwatch_semaphore = asyncio.Semaphore(6)
_twelvedata_fallback_semaphore = asyncio.Semaphore(1)
_twelve_data_quota_exhausted = False


def _f(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


_finviz_speculative_cache = SmartMemory(300, max_items=1)
_finviz_speculative_diagnostics = {"status": "not_run", "http_status": None, "rows_received": 0, "rows_accepted": 0, "error": None}


_FINVIZ_RETRY_SECONDS = 6 * 3600
_finviz_retry = {"at": 0.0}


async def _discover_finviz_speculative(client):
    """Discover high-RVOL, low-float speculative names and retain source diagnostics."""
    global _finviz_speculative_diagnostics
    cached = _finviz_speculative_cache.get("rows")
    if cached is not None:
        _finviz_speculative_diagnostics = {**_finviz_speculative_diagnostics, "status": "cache", "rows_accepted": len(cached), "error": None}
        return [dict(row) for row in cached]
    # Finviz serves CSV export to Elite subscribers only and answers everyone else with a web page.
    # Ask again occasionally instead of on every scan.
    if time.monotonic() < _finviz_retry["at"]:
        _finviz_speculative_diagnostics = {**_finviz_speculative_diagnostics, "status": "requires_subscription"}
        return []
    url = "https://finviz.com/export"
    params = {"v": "111", "f": "sh_avgvol_o500,sh_float_u20,sh_price_u7,sh_relvol_o2,ta_change_u5", "o": "-change"}
    try:
        response = await client.get(url, params=params, headers={
            "User-Agent": "Mozilla/5.0 (compatible; SASPRO-Radar/1.0; +https://github.com/pq070pq/sas)",
            "Accept": "text/csv,text/plain,*/*",
        }, timeout=10, follow_redirects=True)
        if response.status_code in (401, 402, 403):
            _finviz_retry["at"] = time.monotonic() + _FINVIZ_RETRY_SECONDS
        response.raise_for_status()
        body = response.text.lstrip("\ufeff")
        if not body.strip():
            raise ValueError("Finviz returned an empty response")
        if "<html" in body[:500].lower() or "<!doctype" in body[:500].lower():
            _finviz_retry["at"] = time.monotonic() + _FINVIZ_RETRY_SECONDS
            raise ValueError("Finviz returned HTML instead of CSV")
        reader = csv.DictReader(io.StringIO(body))
        headers = [str(value or "").strip().lower().lstrip("\ufeff") for value in (reader.fieldnames or [])]
        if not ({"ticker", "symbol"} & set(headers)):
            raise ValueError("Finviz CSV is missing the ticker/symbol column")
        rows = []
        received = 0
        for raw in reader:
            received += 1
            item = {str(key or "").strip().lower().lstrip("\ufeff"): value for key, value in raw.items()}
            symbol = str(item.get("ticker") or item.get("symbol") or "").strip().upper()
            if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", symbol):
                continue
            def number(*keys):
                for key in keys:
                    value = item.get(key)
                    if value not in (None, "", "-", "N/A"):
                        cleaned = str(value).replace(",", "").replace("%", "").replace("$", "").strip()
                        try:
                            return float(cleaned)
                        except (TypeError, ValueError):
                            pass
                return None
            price = number("price")
            change = number("change", "change %", "change_pct")
            volume = number("volume", "vol")
            if price is None or not (0.30 <= price <= 6.00):
                continue
            if change is None or change < 5.0 or volume is None or volume <= 0:
                continue
            rows.append({
                "symbol": symbol, "company": item.get("company") or symbol,
                "price": price, "change_pct": change, "volume": volume,
                "exchange": "US", "source": "Finviz public screener",
                "radar_type": "intraday_speculative", "finviz_speculative": True,
                "finviz_filter": "avgvol>500K,float<20M,price<7,RVOL>2,change>=5%",
                "finviz_snapshot": True, "finviz_change_pct": change,
                "finviz_price": price, "finviz_volume": volume,
            })
        _finviz_speculative_diagnostics = {
            "status": "ok", "http_status": response.status_code,
            "rows_received": received, "rows_accepted": len(rows), "error": None,
        }
        _finviz_speculative_cache.put("rows", rows)
        logger.info("RADAR_FINVIZ_SPECULATIVE diagnostics=%s", _finviz_speculative_diagnostics)
        return rows
    except Exception as exc:
        _finviz_speculative_diagnostics = {
            **_finviz_speculative_diagnostics, "status": "error",
            "error": f"{type(exc).__name__}: {str(exc)[:240]}",
        }
        logger.warning("RADAR_FINVIZ_SPECULATIVE_FAILED diagnostics=%s", _finviz_speculative_diagnostics)
        return []



async def discover_finviz_speculative_candidates():
    """Fetch Finviz's dedicated speculative universe for the independent radar.

    Keep this source isolated from the main strategy scanner so its candidates
    cannot silently alter the main radar's selection or confirmation thresholds.
    """
    timeout = min(float(settings.panwatch_timeout_seconds), 10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        rows = await _discover_finviz_speculative(client)
    candidates = [
        dict(row) for row in (rows or [])
        if isinstance(row, dict) and row.get("finviz_speculative") is True
    ]
    logger.info(
        "RADAR_FINVIZ_SPECULATIVE_DISCOVERY rows=%d diagnostics=%s",
        len(candidates), _finviz_speculative_diagnostics,
    )
    return candidates


async def discover_speculative_candidates():
    """Candidates for the speculative radar from the sources the app already reads.

    Finviz is merged in when it answers. Every row still has to pass the session price,
    volume, momentum and share-count checks; this list only decides which symbols are checked.
    """
    timeout = min(float(settings.panwatch_timeout_seconds), 12.0)
    names = ("finviz", "panwatch", "nasdaq", "openterminal")
    async with httpx.AsyncClient(timeout=timeout) as client:
        results = await asyncio.gather(
            _discover_finviz_speculative(client),
            _discover_panwatch(client, 0.30, 6.00),
            _discover_us_exchanges(client, 0.30, 6.00),
            _discover_openterminal(client, 0.30, 6.00),
            return_exceptions=True,
        )
    merged = {}
    counts = {}
    for name, rows in zip(names, results):
        if isinstance(rows, Exception):
            counts[name] = type(rows).__name__
            continue
        counts[name] = len(rows or [])
        for row in rows or []:
            if not isinstance(row, dict) or not _is_allowed_exchange(row) or _is_excluded_security(row):
                continue
            symbol = str(row.get("symbol") or "").upper().strip()
            price = _f(row.get("price"), 0)
            change = _f(row.get("change_pct"), 0)
            volume = _f(row.get("volume"), 0)
            if not symbol or not (0.30 <= price <= 6.00) or not change >= 5.0 or volume <= 0:
                continue
            if symbol not in merged or volume > merged[symbol]["volume"]:
                merged[symbol] = {
                    "symbol": symbol, "price": price, "change_pct": change, "volume": volume,
                    "source": row.get("source") or name, "speculative_candidate": True,
                }
    logger.info("SPECULATIVE_DISCOVERY sources=%s candidates=%d", counts, len(merged))
    return list(merged.values())


def _normalize_exchange(value):
    exchange = str(value or "").upper().strip()
    exchange = exchange.replace("_", " ").replace("-", " ")
    if exchange in {"NASDAQ", "NMS", "NGM", "NCM"}:
        return "NASDAQ"
    if exchange in {"NYSE", "NYQ", "NYS"}:
        return "NYSE"
    if exchange in {"AMEX", "ASE", "XASE"}:
        return "AMEX"
    return exchange


def _is_allowed_exchange(row):
    exchange = _normalize_exchange(row.get("exchange") or row.get("mic_code"))
    # Some US-wide movers feeds (PanWatch/Twelve Data) omit the venue.
    # Their endpoint is already scoped to US equities, so retain the row as
    # "US" rather than silently eliminating the candidate before staging.
    return exchange in ALLOWED_EXCHANGES or exchange == "US"


def _extract_candle_rows(payload):
    """Unwrap common OHLCV response envelopes without assuming one provider schema."""
    current = payload
    for _ in range(5):
        if isinstance(current, list):
            return current
        if not isinstance(current, dict):
            return []
        found = None
        for key in ("data", "results", "items", "klines", "candles", "values", "history", "prices"):
            value = current.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                found = value
                break
        if found is None:
            return []
        current = found
    return current if isinstance(current, list) else []


def _parse_candles(rows):
    out = []
    for row in rows or []:
        try:
            out.append({
                "open": _f(row["open"]),
                "high": _f(row["high"]),
                "low": _f(row["low"]),
                "close": _f(row["close"]),
                "volume": _f(row.get("volume")),
            })
        except (TypeError, ValueError, KeyError):
            continue
    return out


def _local_levels(candles):
    supports, resistances = [], []
    for i in range(2, len(candles) - 2):
        c = candles[i]
        if c["low"] <= candles[i-1]["low"] and c["low"] <= candles[i-2]["low"] and c["low"] <= candles[i+1]["low"] and c["low"] <= candles[i+2]["low"]:
            supports.append(c["low"])
        if c["high"] >= candles[i-1]["high"] and c["high"] >= candles[i-2]["high"] and c["high"] >= candles[i+1]["high"] and c["high"] >= candles[i+2]["high"]:
            resistances.append(c["high"])
    return supports, resistances


def _near(level, price, pct=0.04):
    return price > 0 and abs(level - price) / price <= pct


def _analyze_breakout(candles, price, rvol, resistances):
    """Evaluate breakout evidence using close, volume, continuation and retest.

    This follows the supplied breakout guide: a brief level touch is not enough;
    confirmation comes from closing above resistance, supportive volume,
    continuation and, when present, a successful retest. The function only uses
    observed OHLCV data and never invents a level.
    """
    last = candles[-1]
    prev = candles[-2]
    broken_levels = [x for x in resistances if x < price]
    breakout_level = max(broken_levels, default=None)
    resistance_above = min([x for x in resistances if x > price], default=None)

    empty = {
        "level": breakout_level,
        "next_resistance": resistance_above,
        "close_above": False,
        "volume_confirmed": False,
        "continuation": False,
        "retest": False,
        "fake": False,
        "confirmed": False,
        "extension_pct": None,
        "room_pct": ((resistance_above / price) - 1) * 100 if resistance_above and price else None,
    }
    if breakout_level is None or price <= 0:
        return empty

    close_above = last["close"] > breakout_level * 1.003
    volume_confirmed = rvol >= 1.5
    continuation = close_above and (
        last["close"] >= prev["close"] or last["close"] >= last["open"]
    )
    retest_touched = any(
        c["low"] <= breakout_level * 1.01 and c["close"] >= breakout_level * 0.995
        for c in candles[-6:-1]
    )
    retest = bool(retest_touched and last["close"] > breakout_level * 1.003)
    fake = bool(
        (last["high"] > breakout_level * 1.005 and last["close"] < breakout_level * 0.995)
        or (prev["high"] > breakout_level * 1.005 and last["close"] < breakout_level * 0.995)
    )
    extension_pct = ((price / breakout_level) - 1) * 100 if breakout_level else None
    confirmed = bool(
        close_above
        and volume_confirmed
        and continuation
        and not fake
        and extension_pct is not None
        and extension_pct <= 8.0
    )

    return {
        "level": breakout_level,
        "next_resistance": resistance_above,
        "close_above": close_above,
        "volume_confirmed": volume_confirmed,
        "continuation": continuation,
        "retest": retest,
        "fake": fake,
        "confirmed": confirmed,
        "extension_pct": round(extension_pct, 2) if extension_pct is not None else None,
        "room_pct": round(((resistance_above / price) - 1) * 100, 2) if resistance_above and price else None,
    }


def _pivot_points(candles, lookback=60):
    """Extract alternating swing highs/lows for chart-pattern detection."""
    rows = candles[-lookback:]
    pivots = []
    for i in range(2, len(rows) - 2):
        cur = rows[i]
        is_low = cur["low"] <= rows[i-1]["low"] and cur["low"] <= rows[i-2]["low"] and cur["low"] <= rows[i+1]["low"] and cur["low"] <= rows[i+2]["low"]
        is_high = cur["high"] >= rows[i-1]["high"] and cur["high"] >= rows[i-2]["high"] and cur["high"] >= rows[i+1]["high"] and cur["high"] >= rows[i+2]["high"]
        if is_low:
            pivots.append(("L", i, cur["low"]))
        if is_high:
            pivots.append(("H", i, cur["high"]))
    clean = []
    for p in pivots:
        if clean and clean[-1][0] == p[0]:
            if (p[0] == "L" and p[2] < clean[-1][2]) or (p[0] == "H" and p[2] > clean[-1][2]):
                clean[-1] = p
        else:
            clean.append(p)
    return clean


def _detect_chart_patterns(candles, price, rvol):
    """Detect confirmed bullish double-bottom / inverse H&S and bearish H&S."""
    pivots = _pivot_points(candles, 70)
    patterns = {
        "double_bottom": False,
        "double_bottom_neckline": None,
        "double_bottom_confirmed": False,
        "inverse_head_shoulders": False,
        "inverse_hs_neckline": None,
        "inverse_hs_confirmed": False,
        "head_shoulders": False,
        "head_shoulders_neckline": None,
    }

    for i in range(len(pivots) - 2):
        a, b, d = pivots[i:i+3]
        if a[0] != "L" or b[0] != "H" or d[0] != "L":
            continue
        if abs(a[2] - d[2]) / max(price, 0.0001) > 0.10:
            continue
        if b[2] <= max(a[2], d[2]) * 1.04:
            continue
        neckline = b[2]
        patterns["double_bottom"] = True
        patterns["double_bottom_neckline"] = neckline
        patterns["double_bottom_confirmed"] = price > neckline * 1.005 and rvol >= 1.15

    for i in range(len(pivots) - 4):
        p = pivots[i:i+5]
        if [x[0] for x in p] != ["L", "H", "L", "H", "L"]:
            continue
        left_shoulder, left_neck, head, right_neck, right_shoulder = p
        shoulders = (left_shoulder[2] + right_shoulder[2]) / 2
        if abs(left_shoulder[2] - right_shoulder[2]) / max(price, 0.0001) > 0.10:
            continue
        if head[2] >= shoulders * 0.96:
            continue
        neckline = (left_neck[2] + right_neck[2]) / 2
        if neckline <= shoulders:
            continue
        patterns["inverse_head_shoulders"] = True
        patterns["inverse_hs_neckline"] = neckline
        patterns["inverse_hs_confirmed"] = price > neckline * 1.005 and rvol >= 1.15

    for i in range(len(pivots) - 4):
        p = pivots[i:i+5]
        if [x[0] for x in p] != ["H", "L", "H", "L", "H"]:
            continue
        left_shoulder, left_neck, head, right_neck, right_shoulder = p
        shoulders = (left_shoulder[2] + right_shoulder[2]) / 2
        if abs(left_shoulder[2] - right_shoulder[2]) / max(price, 0.0001) > 0.10:
            continue
        if head[2] <= shoulders * 1.04:
            continue
        neckline = (left_neck[2] + right_neck[2]) / 2
        patterns["head_shoulders"] = True
        patterns["head_shoulders_neckline"] = neckline

    return patterns

def _parse_money(value):
    if value is None:
        return 0.0
    text = str(value).replace("$", "").replace(",", "").replace("%", "").strip()
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _momentum_time_filter():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/New_York"))
    hour = now.hour

    # Allow the scanner to run during the broker-supported overnight session
    # (20:00–04:00 ET). Overnight volume is thinner, so use the conservative
    # opening-session RVOL threshold rather than the daytime time-ramped values.
    if hour >= 20 or hour < 4:
        return MOMENTUM_RVOL_THRESHOLDS[10], now

    # Premarket (04:00–09:59 ET): scan with the conservative opening threshold.
    # This avoids silently disabling the radar during premarket.
    if 4 <= hour < 10:
        return MOMENTUM_RVOL_THRESHOLDS[10], now

    # Regular session and after-hours use the closest available time bucket.
    # Between 17:00–19:59 ET use the final conservative bucket.
    effective_hour = min(16, hour)
    return MOMENTUM_RVOL_THRESHOLDS.get(effective_hour, MOMENTUM_RVOL_THRESHOLDS[16]), now


def _yahoo_ohlcv_allowed_for_session(now=None):
    """Allow Yahoo daily candles only during active US equity sessions.

    Yahoo is intentionally excluded on US market holidays, weekends, and the
    broker-supported overnight session. This is a historical-candle fallback,
    not a substitute for a timestamped live quote.
    """
    from .market_calendar import market_status

    status = market_status(now)
    return bool(
        not status.get("holiday")
        and status.get("session") in {"premarket", "regular", "afterhours"}
    )


def _is_excluded_security(row):
    name = str(row.get("name") or "").upper()
    symbol = str(row.get("symbol") or "").upper()
    quote_type = str(row.get("quote_type") or row.get("quoteType") or "").upper()
    security_type = str(row.get("security_type") or "").upper()
    excluded = (
        "PREFERRED", "PREF ", "WARRANT", "RIGHT", "UNIT",
        "DEPOSITARY", "ADR", "AMERICAN DEPOSITARY", "SPAC", "ETF", "FUND", "TRUST",
        "SPECIAL PURPOSE ACQUISITION",
    )
    if any(token in name for token in excluded):
        return True
    if quote_type not in {"", "EQUITY"}:
        return True
    if security_type and security_type not in {"EQUITY", "COMMON STOCK"}:
        return True
    if symbol.endswith((".WS", ".WT", ".W", ".U")):
        return True
    return False


def _parse_yahoo_number(value):
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").replace("$", "").replace("%", "").strip()
    multipliers = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
    if text and text[-1].upper() in multipliers:
        try:
            return float(text[:-1]) * multipliers[text[-1].upper()]
        except ValueError:
            return 0.0
    return _f(text, 0.0)


def _momentum_rvol_10d(candles):
    if len(candles) < 11:
        return None
    today_volume = _f(candles[-1].get("volume"), 0)
    baseline = sum(_f(x.get("volume"), 0) for x in candles[-11:-1]) / 10.0
    return today_volume / baseline if baseline > 0 else None


def _is_gap_watch_candidate(row):
    """Recognize a genuine breakout from the configured $0.30-$6.00 universe.

    A current price above $6 is watch-only when the prior close was inside the
    configured universe and the move/volume confirm an exceptional gap. There
    is deliberately no arbitrary current-price ceiling: a JEM-like move must
    remain discoverable after it clears $12. This is discovery eligibility,
    never a confirmed trade or permission to chase an extended price.
    """
    price = _f(
        row.get("price") or row.get("regularMarketPrice") or row.get("current_price"),
        0.0,
    )
    change_pct = _f(
        row.get("change_pct")
        if row.get("change_pct") is not None
        else row.get("regularMarketChangePercent"),
        0.0,
    )
    previous_close = _f(
        row.get("previous_close")
        or row.get("regularMarketPreviousClose")
        or row.get("regularMarketPreviousCloseRaw")
        or row.get("previousClose")
        or row.get("prevClose"),
        0.0,
    )
    # Some gainers feeds omit previous close but provide the exact daily
    # percentage change. Reconstruct it only from that observed quote field.
    if previous_close <= 0 and price > 0 and change_pct > -100:
        previous_close = price / (1.0 + change_pct / 100.0)
    volume = _f(row.get("volume") or row.get("regularMarketVolume"), 0.0)
    return bool(
        price > MAX_PRICE
        and MIN_PRICE <= previous_close <= MAX_PRICE
        and change_pct >= MOMENTUM_SMALL_MIN_GAIN
        and volume > MOMENTUM_SMALL_MIN_VOLUME
        and not _is_excluded_security(row)
    )


def _is_radar_universe_candidate(row, price_min=MIN_PRICE, price_max=MAX_PRICE):
    """Accept the normal price band plus verified breakouts originating inside it."""
    price = _f(
        row.get("price") or row.get("regularMarketPrice") or row.get("current_price"),
        0.0,
    )
    return price_min <= price <= price_max or _is_gap_watch_candidate(row)


def _classify_momentum_candidate(row):
    """Classify a fallback row using the same user-defined momentum rules."""
    price = _f(row.get("price"), 0)
    change_pct = _f(row.get("change_pct"), 0)
    volume = _f(row.get("volume"), 0)
    market_cap = _f(row.get("market_cap"), 0)
    # Preserve the established small-stock classification first. The early
    # staging lane only labels candidates that have not already qualified as
    # standard small momentum, so boundary and downstream section logic stay
    # backward-compatible.
    if (
        MIN_PRICE <= price <= MAX_PRICE
        and change_pct > MOMENTUM_SMALL_MIN_GAIN
        and volume > MOMENTUM_SMALL_MIN_VOLUME
    ):
        return "small"
    # Early staging lane: admit low-priced US names before a 10% daily run,
    # but keep them as candidates only; final confirmation gates remain intact.
    if (
        MIN_PRICE <= price <= MAX_PRICE
        and change_pct >= 4.0
        and volume >= 250_000.0
    ):
        return "early_mover"
    if (
        market_cap > MOMENTUM_LARGE_MIN_MARKET_CAP
        and change_pct > MOMENTUM_LARGE_MIN_GAIN
    ):
        return "large"
    return None


async def _apply_daily_momentum_filter(candidates):
    threshold, now = _momentum_time_filter()
    if threshold is None:
        return [], {"session_date": now.strftime("%Y-%m-%d"), "status": "outside_main_session"}

    # The SAS PRO radar is intentionally scoped to US equities priced $0.30-$6.
    # Drop out-of-range rows before requesting historical candles; the broad
    # gainers feed can also include larger-cap names above this user's target.
    candidates = [
        row for row in candidates
        if (
            MIN_PRICE <= _f(
                row.get("price") or row.get("regularMarketPrice") or row.get("current_price"),
                0.0,
            ) <= MAX_PRICE
            or _is_gap_watch_candidate(row)
        )
        and not _is_excluded_security(row)
    ]
    if not candidates:
        return [], {"session_date": now.strftime("%Y-%m-%d"), "status": "no_candidates_in_price_range"}

    semaphore = asyncio.Semaphore(12)

    # Use Twelve Data only for a tiny, deterministic subset when PanWatch is
    # unavailable; other candidates continue through the keyless shared OHLCV
    # fallback chain. This repairs the RVOL gate without spending credits on
    # every discovered symbol.
    # Spend the tightly capped Twelve Data fallback budget on the actual
    # requested low-priced US equity universe, not larger-cap rows that may
    # enter the broad gainers feed. This keeps the same maximum call count.
    fallback_candidates = [
        row for row in candidates
        if MIN_PRICE <= _f(row.get("price"), 0.0) <= MAX_PRICE
        and _is_allowed_exchange(row)
        and not _is_excluded_security(row)
        and row.get("symbol")
    ]
    def _fallback_candle_priority(item):
        # Do not spend the tiny historical-data budget on the biggest daily
        # spikes by default: those are commonly exhausted/chase-risk names.
        # Prefer tradable, liquid movers with enough momentum to matter but
        # without selecting only the most extended stocks on every cycle.
        change_pct = _f(item.get("change_pct"), 0.0)
        volume = _f(item.get("volume"), 0.0)
        price = _f(item.get("price"), 0.0)
        section = str(item.get("momentum_section") or "").lower()
        moderate_move = 1 if 4.0 <= change_pct <= 25.0 else 0
        early_setup = 1 if section in {"early_mover", "movement", "small"} else 0
        liquid = min(volume, 10_000_000.0) / 10_000_000.0
        in_price_range = 1 if MIN_PRICE <= price <= MAX_PRICE else 0
        # Lexicographic priority keeps in-range/moderate/liquid candidates ahead
        # of runaway gainers; volume breaks ties without dominating the ranking.
        return (in_price_range, moderate_move, early_setup, liquid, -abs(change_pct - 12.0))

    fallback_limit = max(0, min(int(settings.twelve_data_scan_fallback_symbols or 0), 3))
    fallback_symbols = {
        str(row.get("symbol") or "").upper()
        for row in sorted(fallback_candidates, key=_fallback_candle_priority, reverse=True)[:fallback_limit]
    }

    async def enrich(row):
        symbol = str(row.get("symbol") or "").upper()
        async with semaphore:
            async with httpx.AsyncClient(timeout=min(settings.panwatch_timeout_seconds, 20)) as client:
                candles, source = await _get_analysis_candles(
                    client,
                    symbol,
                    allow_twelve_fallback=symbol in fallback_symbols,
                    # Historical RVOL candles may use Yahoo only while a US
                    # premarket/regular/afterhours session is active. Never use
                    # it on holidays, weekends, or overnight sessions.
                    allow_yahoo=_yahoo_ohlcv_allowed_for_session(now),
                )
        rvol10 = _momentum_rvol_10d(candles)
        if rvol10 is None:
            return None
        section = str(row.get("momentum_section") or "").lower()
        if section not in threshold and section != "gap_watch":
            price = _f(row.get("price"), 0)
            change_pct = _f(row.get("change_pct"), 0)
            volume = _f(row.get("volume"), 0)
            market_cap = _f(row.get("market_cap"), 0)
            if _is_gap_watch_candidate(row):
                section = "gap_watch"
            elif (
                MIN_PRICE <= price <= MAX_PRICE
                and change_pct >= 4.0
                and volume >= 250_000.0
            ):
                section = "early_mover"
            elif (
                MIN_PRICE <= price <= MAX_PRICE
                and change_pct > MOMENTUM_SMALL_MIN_GAIN
                and volume > MOMENTUM_SMALL_MIN_VOLUME
            ):
                section = "small"
            elif (
                market_cap > MOMENTUM_LARGE_MIN_MARKET_CAP
                and change_pct > MOMENTUM_LARGE_MIN_GAIN
            ):
                section = "large"
            else:
                return None

        # Early movers are admitted to technical staging with a lower RVOL
        # threshold; this is not a publish pass. Final strategy gates still apply.
        # Be defensive against legacy/unknown section labels: the time-bucket
        # threshold map only defines "small" and "large". Never let a new lane
        # label raise KeyError and abort the whole discovery batch.
        required = 0.8 if section in {"early_mover", "gap_watch"} else threshold.get(section)
        if required is None:
            logger.warning(
                "RADAR_MOMENTUM_UNKNOWN_SECTION symbol=%s section=%s known_sections=%s",
                symbol, section, sorted(threshold),
            )
            return None
        if rvol10 <= required:
            return None
        result = dict(row)
        result["momentum_section"] = section
        result["momentum_rvol_10d"] = round(rvol10, 2)
        result["momentum_rvol_threshold"] = required
        result["momentum_candle_source"] = source
        result["momentum_session_verified"] = True
        result["momentum_warning_under_1"] = bool(result["price"] < 1.0)
        result["gap_watch_only"] = section == "gap_watch"
        if section == "gap_watch":
            result["opportunity_status"] = "watch"
            result["gap_watch_reason"] = "تجاوز حد السعر؛ إغلاق سابق داخل نطاق الرادار، يحتاج تأكيدًا فنيًا قبل النشر"
        return result

    enriched = await asyncio.gather(*(enrich(row) for row in candidates), return_exceptions=False)
    accepted = [x for x in enriched if x]
    accepted.sort(key=lambda x: float(x.get("momentum_rvol_10d") or 0), reverse=True)
    return accepted, {
        "session_date": now.strftime("%Y-%m-%d"),
        "asof_ny": now.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "rvol_thresholds": threshold,
        "accepted": len(accepted),
    }


async def _discover_licensed_market_data(client, price_min=MIN_PRICE, price_max=MAX_PRICE):
    """Optional adapter for a licensed market-data feed.

    The provider must be explicitly configured through LICENSED_MARKET_DATA_URL
    and LICENSED_MARKET_DATA_API_KEY. Expected response: a JSON list of rows,
    or {"data": [...]} where each row contains symbol, price, volume and
    optionally name, change_pct, exchange and market_cap.
    No web scraping is performed here.
    """
    url = str(getattr(settings, "licensed_market_data_url", "") or "").strip()
    api_key = str(getattr(settings, "licensed_market_data_api_key", "") or "").strip()
    if not url or not api_key:
        return []
    try:
        r = await client.get(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=max(3, int(getattr(settings, "licensed_market_data_timeout_seconds", 10))),
            params={"market": "US", "asset_type": "stock"},
        )
        r.raise_for_status()
        payload = r.json()
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            return []
    except Exception as exc:
        logger.warning("LICENSED_MARKET_DATA_FAILED error=%s", type(exc).__name__)
        return []

    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or row.get("ticker") or "").upper().strip()
        price = _f(row.get("price") if row.get("price") is not None else row.get("last"), 0)
        volume = _f(row.get("volume") if row.get("volume") is not None else row.get("day_volume"), 0)
        change_pct = _f(row.get("change_pct") if row.get("change_pct") is not None else row.get("percent_change"), 0)
        candidate = {
            "symbol": symbol,
            "name": row.get("name") or row.get("company_name") or symbol,
            "price": price, "change_pct": change_pct,
            "previous_close": _f(row.get("previous_close") or row.get("previousClose")),
            "volume": volume, "market_cap": _f(row.get("market_cap"), 0),
            "exchange": _normalize_exchange(row.get("exchange") or row.get("mic_code")),
        }
        if not symbol or price <= 0 or volume <= 0 or not _is_radar_universe_candidate(candidate, price_min, price_max):
            continue
        exchange = candidate["exchange"]
        if exchange not in ALLOWED_EXCHANGES:
            exchange = "US"
        out.append({**candidate, "exchange": exchange, "source": "Licensed Market Data"})
    return out

class NasdaqListingUnavailable(RuntimeError):
    """The exchange list could not be read and no recent copy exists."""


_NASDAQ_FRESH_SECONDS = 300
_NASDAQ_MAX_AGE_SECONDS = 900  # older prices must not seed a live scan
_NASDAQ_RETRY_SECONDS = 300
_NASDAQ_WAIT_SECONDS = 8.0
_nasdaq_state = {"rows": {}, "task": None, "retry_at": 0.0, "error": None}


async def _refresh_nasdaq_listing():
    """Read the three exchange lists one after another; each is several megabytes."""
    failed = None
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=8.0)) as client:
        for exchange in ("NASDAQ", "NYSE", "AMEX"):
            status = None
            try:
                response = await client.get(
                    "https://api.nasdaq.com/api/screener/stocks",
                    params={"tableonly": "true", "limit": 5000, "offset": 0, "exchange": exchange, "download": "true"},
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/146.0.0.0 Safari/537.36",
                        "Accept": "application/json,text/plain,*/*",
                        "Accept-Language": "en-US,en;q=0.9",
                        "Origin": "https://www.nasdaq.com",
                        "Referer": "https://www.nasdaq.com/market-activity/stocks/screener",
                    },
                )
                status = response.status_code
                response.raise_for_status()
                rows = ((response.json().get("data") or {}).get("rows") or [])
                if not rows:
                    raise ValueError("empty list")
                _nasdaq_state["rows"][exchange] = (time.monotonic(), rows)
            except Exception as exc:
                failed = type(exc).__name__
                logger.warning("PUBLIC_SCREENER_FAILED exchange=%s status=%s error=%s", exchange, status, failed)
                # The other two lists come from the same host; do not wait for each to time out.
                break
    _nasdaq_state["error"] = failed
    _nasdaq_state["retry_at"] = time.monotonic() + (_NASDAQ_RETRY_SECONDS if failed else 0)


async def _nasdaq_listing():
    """Rows per exchange from a shared copy. A slow refresh continues in the background for the next scan."""
    now = time.monotonic()
    rows = _nasdaq_state["rows"]
    fresh = len(rows) == 3 and all(now - stamp < _NASDAQ_FRESH_SECONDS for stamp, _ in rows.values())
    task = _nasdaq_state["task"]
    if not fresh and (task is None or task.done()) and now >= _nasdaq_state["retry_at"]:
        task = _nasdaq_state["task"] = asyncio.create_task(_refresh_nasdaq_listing(), name="nasdaq-listing")
    if not fresh and task is not None and not task.done():
        await asyncio.wait({task}, timeout=_NASDAQ_WAIT_SECONDS)
    now = time.monotonic()
    usable = {name: items for name, (stamp, items) in _nasdaq_state["rows"].items() if now - stamp < _NASDAQ_MAX_AGE_SECONDS}
    if not usable:
        raise NasdaqListingUnavailable(_nasdaq_state["error"] or "still loading")
    return usable


async def _discover_us_exchanges(client, price_min=MIN_PRICE, price_max=MAX_PRICE):
    """Public exchange screener, filtered from the shared exchange lists."""
    excluded_words = (
        "WARRANT", "RIGHT", "UNIT", "PREFERRED", "ETF",
        "NOTE", "DEPOSITARY", "TRUST", "FUND",
    )

    def select_rows(exchange, rows):
        out = []
        for row in rows:
            symbol = str(row.get("symbol") or "").upper().strip()
            name = str(row.get("name") or "").strip()
            price = _parse_money(row.get("lastsale"))
            change_pct = _parse_money(row.get("pctchange"))
            volume = _parse_money(row.get("volume"))
            market_cap = _parse_money(row.get("marketCap"))
            if not symbol or not name or _is_excluded_security(row):
                continue
            if any(word in name.upper() for word in excluded_words):
                continue
            candidate = {
                "symbol": symbol, "name": name, "price": price,
                "change_pct": change_pct, "volume": volume,
                "previous_close": _parse_money(row.get("previous_close") or row.get("previousClose") or row.get("prevClose")),
                "market_cap": market_cap, "exchange": exchange,
            }
            if not _is_radar_universe_candidate(candidate, price_min, price_max) or volume <= 0:
                continue
            out.append({**candidate, "source": "Public US Exchange Screener"})
        return out

    listing = await _nasdaq_listing()
    return [row for exchange, rows in listing.items() for row in select_rows(exchange, rows)]

async def _discover_openterminal(client, price_min=MIN_PRICE, price_max=MAX_PRICE):
    """Secondary live screener source from the bundled OpenTerminal service."""
    base = settings.openterminal_api_url.rstrip("/")
    if not base:
        return []
    try:
        r = await client.get(
            f"{base}/api/screener",
            params={
                "market": "us",
                "changeMin": 0,
                "sort": "changePercent",
                "dir": "desc",
            },
        )
        r.raise_for_status()
        rows = r.json()
    except Exception:
        return []

    out = []
    for row in rows or []:
        exchange = _normalize_exchange(row.get("exchange"))
        symbol = str(row.get("symbol") or "").upper().strip()
        price = _f(row.get("price"), -1)
        change_pct = _f(row.get("changePercent") if row.get("changePercent") is not None else row.get("change_pct"))
        candidate = {
            "symbol": symbol, "name": row.get("name") or symbol,
            "price": price, "change_pct": change_pct,
            "previous_close": _f(row.get("previous_close") or row.get("previousClose") or row.get("prevClose")),
            "volume": _f(row.get("volume")), "market_cap": _f(row.get("marketCap")),
            "exchange": "NASDAQ",
        }
        if exchange not in ALLOWED_EXCHANGES or not symbol or not _is_radar_universe_candidate(candidate, price_min, price_max):
            continue
        out.append({**candidate, "source": "OpenTerminal / TradingView"})
    return out

async def _discover_twelvedata(client, price_min=MIN_PRICE, price_max=MAX_PRICE):
    # Optional fallback only. /market_movers may require a higher plan.
    if not (settings.twelve_data_api_key or settings.twelve_data_api_keys):
        return []
    try:
        r = await twelve_call(client.get, "https://api.twelvedata.com/market_movers/stocks",
            params={
                "apikey": settings.twelve_data_api_key,
                "direction": "gainers",
                "outputsize": 50,
                "country": "USA",
            },
        )
        r.raise_for_status()
        rows = r.json().get("values") or []
    except Exception:
        return []
    out = []
    for row in rows:
        exchange = _normalize_exchange(row.get("exchange") or row.get("mic_code"))
        # Twelve Data movers may omit exchange; the endpoint is explicitly USA.
        # Keep the row for the US radar and preserve the exchange as unknown
        # instead of silently deleting an otherwise valid live mover.
        if exchange not in ALLOWED_EXCHANGES:
            exchange = "US"
        symbol = str(row.get("symbol") or "").upper().strip()
        price = _f(row.get("last"), -1)
        candidate = {
            "symbol": symbol, "name": row.get("name") or symbol,
            "price": price, "change_pct": _f(row.get("percent_change")),
            "previous_close": _f(row.get("previous_close") or row.get("previousClose")),
            "volume": _f(row.get("volume")), "exchange": exchange,
        }
        if symbol and _is_radar_universe_candidate(candidate, price_min, price_max):
            out.append({**candidate, "source": "Twelve Data Movers"})
    return out


def _panwatch_discovery_rows(payload):
    """Extract stock rows from PanWatch discovery responses without assuming a bare list."""
    current = payload
    for _ in range(4):
        if isinstance(current, list):
            return [row for row in current if isinstance(row, dict)]
        if not isinstance(current, dict):
            return []
        if current.get("symbol"):
            return [current]
        nested = None
        for key in ("data", "results", "items", "stocks", "values"):
            value = current.get(key)
            if isinstance(value, (list, dict)):
                nested = value
                break
        if nested is None:
            return []
        current = nested
    return [row for row in current if isinstance(row, dict)] if isinstance(current, list) else []


async def _discover_panwatch(client, price_min=MIN_PRICE, price_max=MAX_PRICE):
    base = settings.panwatch_base_url.rstrip("/")
    try:
        r = await client.get(
            f"{base}/api/discovery/stocks",
            params={"market": "US", "mode": "gainers", "limit": 5000},
        )
        r.raise_for_status()
        payload = r.json()
    except Exception as exc:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        logger.warning(
            "MARKET_MOVERS_SOURCE_FAILED source=panwatch stage=discovery error=%s status=%s",
            type(exc).__name__, status_code,
        )
        return []

    rows = _panwatch_discovery_rows(payload)
    if not rows and payload:
        keys = sorted(payload.keys())[:12] if isinstance(payload, dict) else []
        logger.warning(
            "MARKET_MOVERS_SOURCE_INVALID_PAYLOAD source=panwatch payload_type=%s keys=%s",
            type(payload).__name__, keys,
        )

    out = []
    for row in rows:
        symbol = str(row.get("symbol") or "").upper().strip()
        price = _f(row.get("price"), -1)
        change_pct = _f(row.get("change_pct") if row.get("change_pct") is not None else row.get("changePercent"), 0)
        volume = _f(row.get("volume") or row.get("regularMarketVolume"), 0)
        candidate = {
            **row, "symbol": symbol, "price": price,
            "change_pct": change_pct, "volume": volume,
            "previous_close": _f(row.get("previous_close") or row.get("regularMarketPreviousClose") or row.get("previousClose")),
        }
        if not symbol or not _is_radar_universe_candidate(candidate, price_min, price_max):
            continue
        exchange = _normalize_exchange(row.get("exchange") or row.get("mic_code"))
        # PanWatch US discovery is explicitly scoped to the US market and its
        # EastMoney adapter does not expose the exchange field. Do not discard
        # valid US movers merely because that metadata is absent.
        if exchange not in ALLOWED_EXCHANGES:
            exchange = "US"
        out.append({**candidate, "exchange": exchange, "source": "PanWatch"})
    return out


async def discover_low_price_stocks(price_min=MIN_PRICE, price_max=MAX_PRICE):
    global _last_discovery_diagnostics
    """Build a broad, keyless US universe and stage candidates by evidence.

    The staging layer deliberately does not require a large price increase.
    It preserves:
      1) real movers,
      2) unusual-volume names,
      3) liquid quiet/compressing names that may be accumulating,
      4) high-dollar-volume names.
    Detailed OHLCV confirmation happens after staging.
    """
    source_names = ("nasdaq", "openterminal", "twelvedata", "panwatch", "licensed", "tradingview_mcp")
    source_counts = {name: 0 for name in source_names}
    source_errors = {}
    _last_discovery_diagnostics = {
        "source_counts": dict(source_counts), "source_errors": {},
        "merged_candidates": 0, "staged_candidates": 0, "accepted_candidates": 0,
    }

    # Discovery providers are independent; cap this stage so one slow feed cannot leave the UI spinning for a long time.
    async with httpx.AsyncClient(timeout=min(float(settings.panwatch_timeout_seconds), 12.0)) as client:
        sources = await asyncio.gather(
            _discover_us_exchanges(client, price_min, price_max),
            _discover_openterminal(client, price_min, price_max),
            _discover_twelvedata(client, price_min, price_max),
            _discover_panwatch(client, price_min, price_max),
            _discover_licensed_market_data(client, price_min, price_max),
            discover_tradingview_mcp(price_min, price_max),
            return_exceptions=True,
        )

    # Visibility diagnostics: log whether the configured symbols reached each provider adapter.
    # Provider adapters may already filter invalid price/volume/exchange rows; absence here
    # therefore means the symbol did not survive that source adapter in this cycle.
    for source_name, source_rows in zip(source_names, sources):
        if isinstance(source_rows, Exception) or not source_rows:
            continue
        for observed in source_rows:
            observed_symbol = str(observed.get("symbol") or "").upper().strip()
            if observed_symbol in RADAR_DIAGNOSTIC_SYMBOLS:
                logger.info(
                    "RADAR_SYMBOL_DIAGNOSTIC symbol=%s stage=provider_return source=%s price=%s change_pct=%s volume=%s exchange=%s",
                    observed_symbol, source_name, observed.get("price"), observed.get("change_pct"),
                    observed.get("volume"), observed.get("exchange"),
                )

    merged = {}
    for source_name, source_rows in zip(source_names, sources):
        if isinstance(source_rows, Exception):
            source_errors[source_name] = type(source_rows).__name__
            continue
        source_counts[source_name] = len(source_rows or [])
        if source_name == "tradingview_mcp":
            # Shadow-only until a reliable per-quote freshness timestamp is available.
            # Measure overlap for diagnostics but never let MCP-only symbols enter
            # the active candidate universe or publication path.
            shadow_symbols = {
                str(row.get("symbol") or "").upper().strip()
                for row in (source_rows or [])
                if isinstance(row, dict) and str(row.get("symbol") or "").strip()
                and _is_allowed_exchange(row)
            }
            overlap = len(shadow_symbols.intersection(merged))
            logger.info(
                "RADAR_TRADINGVIEW_MCP_SHADOW rows=%d overlap=%d new_candidates=%d enabled=%s",
                len(shadow_symbols), overlap, len(shadow_symbols - set(merged)), True,
            )
            continue
        for row in source_rows or []:
            if not isinstance(row, dict) or not _is_allowed_exchange(row):
                continue
            symbol = str(row.get("symbol") or "").upper().strip()
            price = _f(row.get("price"), 0)
            volume = _f(row.get("volume"), 0)
            if not symbol or _is_excluded_security(row):
                continue
            if not _is_radar_universe_candidate(row, price_min, price_max) or volume <= 0:
                continue
            current = merged.get(symbol)
            # Preserve the Finviz lane tag even when another provider supplies
            # the stronger quote row for the same ticker.
            if source_name == "finviz_speculative":
                if current is None:
                    merged[symbol] = dict(row)
                else:
                    current["finviz_speculative"] = True
                    current["radar_type"] = "intraday_speculative"
                    current["finviz_filter"] = row.get("finviz_filter")
                    current["finviz_snapshot"] = True
                    current["change_pct"] = row.get("change_pct")
                    current["finviz_change_pct"] = row.get("change_pct")
                    current["finviz_price"] = row.get("price")
                    current["finviz_volume"] = row.get("volume")
            # Prefer the row carrying the strongest volume/liquidity evidence.
            elif current is None or (price * volume) > (_f(current.get("price")) * _f(current.get("volume"))):
                merged[symbol] = dict(row)

    universe = list(merged.values())
    for diagnostic_symbol in RADAR_DIAGNOSTIC_SYMBOLS:
        matched_sources = [
            source_name for source_name, source_rows in zip(source_names, sources)
            if not isinstance(source_rows, Exception) and any(
                str(row.get("symbol") or "").upper().strip() == diagnostic_symbol
                for row in (source_rows or [])
            )
        ]
        merged_row = merged.get(diagnostic_symbol)
        logger.info(
            "RADAR_SYMBOL_DIAGNOSTIC symbol=%s stage=universe source_matches=%s merged=%s universe_size=%d",
            diagnostic_symbol, matched_sources, bool(merged_row), len(universe),
        )
        if merged_row:
            logger.info(
                "RADAR_SYMBOL_DIAGNOSTIC symbol=%s stage=merged price=%s change_pct=%s volume=%s exchange=%s source=%s",
                diagnostic_symbol, merged_row.get("price"), merged_row.get("change_pct"),
                merged_row.get("volume"), merged_row.get("exchange"), merged_row.get("source"),
            )
    if not universe:
        _last_discovery_diagnostics = {
            "source_counts": dict(source_counts), "source_errors": dict(source_errors),
            "merged_candidates": 0, "staged_candidates": 0, "accepted_candidates": 0,
        }
        logger.warning("RADAR_DISCOVERY_EMPTY sources=%s errors=%s", source_counts, source_errors)
        return []

    logger.info("RADAR_DISCOVERY sources=%s merged=%d", source_counts, len(universe))

    # Stage a diverse set rather than only gainers.
    by_dollar = sorted(universe, key=lambda x: _f(x.get("price")) * _f(x.get("volume")), reverse=True)
    by_volume = sorted(universe, key=lambda x: _f(x.get("volume")), reverse=True)
    gainers = sorted(
        [x for x in universe if _f(x.get("change_pct")) > 0],
        key=lambda x: (
            _f(x.get("price")) * _f(x.get("volume")),
            _f(x.get("volume")),
            _f(x.get("change_pct")),
        ),
        reverse=True,
    )
    by_move = sorted(universe, key=lambda x: _f(x.get("change_pct")), reverse=True)
    # Quiet names are useful for accumulation; keep liquid names with small daily moves.
    quiet = sorted(
        [x for x in universe if abs(_f(x.get("change_pct"))) <= 4.0],
        key=lambda x: _f(x.get("price")) * _f(x.get("volume")),
        reverse=True,
    )

    staged = {}
    for rows, limit in ((gainers, 320), (by_dollar, 250), (by_volume, 200), (by_move, 180), (quiet, 120)):
        for row in rows[:limit]:
            staged[row["symbol"]] = row

    # Stratified staging: do not let high-dollar-volume movers crowd out
    # quiet/early accumulation candidates. Keep independent slots for each lane,
    # then fill remaining capacity by liquidity. This changes discovery coverage,
    # not the confirmation or anti-chase rules.
    staging_limit = min(max(settings.radar_staging_limit, 180), 300)
    candidates_by_symbol = {}
    lane_plan = (
        # The legacy SAS discovery lanes run throughout supported market sessions.
        # Finviz is intentionally kept out of this all-day scan and runs only in
        # the separate premarket watchlist job.
        (quiet, max(35, staging_limit // 4)),
        (gainers, max(35, staging_limit // 4)),
        (by_volume, max(25, staging_limit // 6)),
        (by_dollar, max(25, staging_limit // 6)),
        (by_move, max(20, staging_limit // 8)),
    )
    for lane_rows, lane_limit in lane_plan:
        for row in lane_rows[:lane_limit]:
            candidates_by_symbol.setdefault(row["symbol"], row)
    # Fill remaining slots with the strongest liquid rows only after every lane
    # has received representation.
    for row in sorted(
        staged.values(),
        key=lambda x: _f(x.get("price")) * _f(x.get("volume")),
        reverse=True,
    ):
        if len(candidates_by_symbol) >= staging_limit:
            break
        candidates_by_symbol.setdefault(row["symbol"], row)
    candidates = list(candidates_by_symbol.values())[:staging_limit]
    for diagnostic_symbol in RADAR_DIAGNOSTIC_SYMBOLS:
        logger.info(
            "RADAR_SYMBOL_DIAGNOSTIC symbol=%s stage=staging staged=%s selected_for_analysis=%s staging_limit=%s",
            diagnostic_symbol, diagnostic_symbol in staged,
            any(str(row.get("symbol") or "").upper() == diagnostic_symbol for row in candidates),
            min(max(settings.radar_staging_limit, 180), 300),
        )
    # مرحلة التأكيد اليومية كانت نقطة الاختناق: 500 سهم × طلبات OHLCV
    # بتزامن 8 كانت تجعل دورة الرادار تتجاوز 10 دقائق. نستخدم عميل HTTP
    # مشتركًا وتزامنًا أعلى مع مهلة مستقلة لكل سهم حتى لا يحتجز سهم واحد
    # الدورة كلها.
    semaphore = asyncio.Semaphore(12)
    analysis_timeout = 24
    stage_stats = {
        "candle_error": 0,
        "insufficient_candles": 0,
        "no_technical_signal": 0,
        "accepted_accumulation": 0,
        "accepted_movement": 0,
        "accepted_breakout_setup": 0,
        "candidate_errors": 0,
    }

    async def stage(row):
        symbol = str(row.get("symbol") or "").upper()
        async with semaphore:
            try:
                async with asyncio.timeout(analysis_timeout):
                    candles, source = await _get_analysis_candles(
                        client,
                        symbol,
                        allow_twelve_fallback=False,
                        allow_yahoo=False,
                    )
            except (asyncio.TimeoutError, httpx.HTTPError, Exception) as exc:
                stage_stats["candle_error"] += 1
                logger.warning("RADAR_STAGE_TIMEOUT_OR_ERROR symbol=%s", symbol)
                if symbol in RADAR_DIAGNOSTIC_SYMBOLS:
                    logger.warning(
                        "RADAR_SYMBOL_DIAGNOSTIC symbol=%s stage=technical_data result=rejected reason=candle_fetch_error error_type=%s",
                        symbol, type(exc).__name__,
                    )
                return None
        if len(candles) < 30:
            stage_stats["insufficient_candles"] += 1
            if symbol in RADAR_DIAGNOSTIC_SYMBOLS:
                logger.warning(
                    "RADAR_SYMBOL_DIAGNOSTIC symbol=%s stage=technical_data result=rejected reason=insufficient_candles candle_count=%d source=%s",
                    symbol, len(candles), source,
                )
            return None

        closes = [x["close"] for x in candles]
        volumes = [max(0.0, x["volume"]) for x in candles]
        price = _f(row.get("price"), closes[-1])
        if price <= 0:
            price = closes[-1]
        # Use live discovery volume for the early-mover gate. Previously,
        # volume was referenced without being defined, raising NameError and
        # aborting the scan when a staged symbol reached this point.
        volume = _f(row.get("volume"), 0.0)

        avg20 = sum(volumes[-21:-1]) / max(1, len(volumes[-21:-1]))
        rvol = volumes[-1] / avg20 if avg20 else 0.0
        recent = candles[-10:]
        ranges = [max(0.0, x["high"] - x["low"]) for x in recent]
        higher_lows = all(recent[i]["low"] >= recent[i-1]["low"] * 0.995 for i in range(1, len(recent)))
        compression = bool(ranges and sum(ranges[-3:]) / 3 <= (sum(ranges) / len(ranges)) * 0.85)
        prior_red = [x["volume"] for x in candles[-20:-10] if x["close"] < x["open"]]
        recent_red = [x["volume"] for x in recent if x["close"] < x["open"]]
        prior_sell_avg = sum(prior_red) / len(prior_red) if prior_red else 0.0
        recent_sell_avg = sum(recent_red) / len(recent_red) if recent_red else 0.0
        selling_dry = bool(
            prior_sell_avg > 0
            and recent_sell_avg <= prior_sell_avg * 0.75
        )

        supports, resistances = _local_levels(candles)
        support = max([x for x in supports if x < price], default=None)
        resistance = min([x for x in resistances if x > price], default=None)
        near_support = bool(support and _near(support, price, 0.10))
        dollar_volume = price * _f(row.get("volume"), 0)
        change = _f(row.get("change_pct"), 0)

        accumulation_signal = bool(
            near_support
            and higher_lows
            and (compression or selling_dry)
            and rvol >= 0.70
            and dollar_volume >= 500_000
        )
        movement_signal = bool(
            change >= 1.0
            and rvol >= 1.10
            and dollar_volume >= 750_000
        )
        breakout_setup = bool(
            resistance
            and 0 <= ((resistance / price) - 1) * 100 <= 5
            and rvol >= 1.00
            and higher_lows
        )

        # Reject only if there is no evidence of either movement or accumulation.
        # Early mover lane: do not discard a genuine, liquid daily gainer
        # solely because candle confirmation is missing/late. It remains labeled
        # unconfirmed and must still pass the downstream final risk/channel gate.
        early_mover = bool(
            change >= 1.0
            and volume >= 75_000
            and dollar_volume >= 250_000
        )
        if not (accumulation_signal or movement_signal or breakout_setup or early_mover):
            stage_stats["no_technical_signal"] += 1
            if symbol in RADAR_DIAGNOSTIC_SYMBOLS:
                logger.info(
                    "RADAR_SYMBOL_DIAGNOSTIC symbol=%s stage=technical_filter result=rejected reason=no_technical_signal price=%s change_pct=%s volume=%s rvol=%s dollar_volume=%s near_support=%s higher_lows=%s compression=%s selling_dry=%s accumulation=%s movement=%s breakout_setup=%s early_mover=%s candle_source=%s",
                    symbol, price, change, row.get("volume"), round(rvol, 3), round(dollar_volume, 2),
                    near_support, higher_lows, compression, selling_dry, accumulation_signal,
                    movement_signal, breakout_setup, early_mover, source,
                )
            return None

        if accumulation_signal:
            stage_stats["accepted_accumulation"] += 1
        elif movement_signal:
            stage_stats["accepted_movement"] += 1
        elif breakout_setup:
            stage_stats["accepted_breakout_setup"] += 1

        if symbol in RADAR_DIAGNOSTIC_SYMBOLS:
            logger.info(
                "RADAR_SYMBOL_DIAGNOSTIC symbol=%s stage=technical_filter result=accepted lane=%s price=%s change_pct=%s volume=%s rvol=%s dollar_volume=%s source=%s",
                symbol, "accumulation" if accumulation_signal else "movement" if (movement_signal or breakout_setup) else "early_mover",
                price, change, row.get("volume"), round(rvol, 3), round(dollar_volume, 2), source,
            )
        gap_watch_only = _is_gap_watch_candidate(row)
        result = dict(row)
        result.update({
            "momentum_section": "gap_watch" if gap_watch_only else "accumulation" if accumulation_signal else "movement" if (movement_signal or breakout_setup) else "early_mover",
            "momentum_rvol_10d": round(rvol, 2),
            "momentum_rvol_threshold": 0.80 if accumulation_signal or gap_watch_only else 1.20,
            "momentum_candle_source": source,
            "momentum_session_verified": True,
            "accumulation_signal": accumulation_signal and not gap_watch_only,
            "movement_signal": (movement_signal or early_mover) and not gap_watch_only,
            "breakout_setup": breakout_setup and not gap_watch_only,
            "early_watch": gap_watch_only or early_mover and not (accumulation_signal or movement_signal or breakout_setup),
            "gap_watch_only": gap_watch_only,
            "opportunity_status": "watch" if gap_watch_only else None,
            "gap_watch_reason": "اختراق فوق 6 دولارات بعد إغلاق سابق داخل نطاق الرادار؛ مراقبة فقط دون مطاردة السعر" if gap_watch_only else None,
            "staging_reason": (
                "اختراق خارج النطاق: مراقبة فقط؛ لا تصدر أهدافًا قبل عودة السعر إلى إعداد فني قابل للتداول"
                if gap_watch_only
                else "تجميع: قرب دعم + قيعان أعلى + انكماش/جفاف بيع"
                if accumulation_signal
                else "حركة: تغير سعري + RVOL غير عادي"
                if movement_signal
                else "اقتراب من مقاومة مع حجم داعم"
                if breakout_setup
                else "مراقبة مبكرة: سهم رابح وسيولته كافية؛ التأكيد الفني النهائي مطلوب"
            ),
        })
        return result

    async with httpx.AsyncClient(timeout=min(settings.panwatch_timeout_seconds, 20)) as client:
        staged_rows = await asyncio.gather(*(stage(row) for row in candidates), return_exceptions=True)
    accepted = []
    for candidate, result in zip(candidates, staged_rows):
        if isinstance(result, Exception):
            stage_stats["candidate_errors"] += 1
            logger.error(
                "RADAR_STAGE_CANDIDATE_FAILED symbol=%s error=%s",
                str(candidate.get("symbol") or "").upper(),
                type(result).__name__,
            )
        elif result:
            accepted.append(result)
    logger.info(
        "RADAR_MOMENTUM_STAGE candidates=%d accepted=%d staging_limit=%d stage_stats=%s",
        len(candidates), len(accepted), min(settings.radar_staging_limit, 300), stage_stats,
    )

    # Keep a parallel early-watch lane on EVERY cycle, not only when the
    # technical lane is completely empty. This was a major blind spot: if even
    # one ticker passed candle confirmation, other live movers vanished.
    # Early-watch names are explicitly unconfirmed and cannot bypass the final
    # quote/liquidity/technical channel gate.
    accepted_symbols = {str(x.get("symbol") or "").upper() for x in accepted}
    early_watch = []
    for row in gainers[:300]:
        symbol = str(row.get("symbol") or "").upper()
        price = _f(row.get("price"), 0)
        volume = _f(row.get("volume"), 0)
        change = _f(row.get("change_pct"), 0)
        dollar_volume = price * volume
        if not symbol or symbol in accepted_symbols or price <= 0 or volume <= 0:
            continue
        # Looser discovery thresholds are for visibility only, not publication.
        if change < 1.0 or volume < 100_000 or dollar_volume < 250_000:
            continue
        early_watch.append({
            **row,
            "momentum_section": "early_mover",
            "momentum_rvol_10d": None,
            "momentum_rvol_threshold": None,
            "momentum_candle_source": "discovery",
            "momentum_session_verified": True,
            "accumulation_signal": False,
            "movement_signal": True,
            "breakout_setup": False,
            "early_watch": True,
            "staging_reason": "مراقبة مبكرة: حركة وسوق نشط؛ ينتظر تأكيد الشموع والسعر الحي",
        })

    accepted.extend(early_watch)
    accepted.sort(
        key=lambda x: (
            not bool(x.get("early_watch")),
            _f(x.get("momentum_rvol_10d")),
            _f(x.get("change_pct")),
            _f(x.get("price")) * _f(x.get("volume")),
        ),
        reverse=True,
    )
    final_candidates = accepted[:settings.radar_shortlist_limit]
    _last_discovery_diagnostics = {
        "source_counts": dict(source_counts), "source_errors": dict(source_errors),
        "merged_candidates": len(universe), "staged_candidates": len(candidates),
        "accepted_candidates": len(final_candidates),
        "stage_stats": dict(stage_stats),
    }
    logger.info(
        "RADAR_SHORTLIST_SPLIT confirmed=%d early_watch=%d total=%d discovery_gainers=%d stage_stats=%s source_errors=%s",
        len(accepted_symbols), len(early_watch), len(final_candidates),
        len(gainers), stage_stats, source_errors,
    )
    return final_candidates



async def _get_analysis_candles(
    client,
    symbol: str,
    allow_twelve_fallback: bool = False,
    min_candles: int = 30,
    allow_yahoo: bool = False,
):
    """Get observed daily OHLCV using existing sources and quota-safe fallbacks."""
    global _twelve_data_quota_exhausted
    key = symbol.upper()
    cached = _candle_cache.get(key)
    if cached:
        cached_candles = cached.get("candles") or []
        cached_source = cached.get("source") or "unavailable"
        if len(cached_candles) >= min_candles:
            return cached_candles, cached_source

    base = settings.panwatch_base_url.rstrip("/")
    candles = []
    try:
        # Fast primary path retained for radar throughput.
        async with asyncio.timeout(8):
            async with _panwatch_semaphore:
                r = await client.get(
                    f"{base}/api/klines/{key}",
                    params={"market": "US", "days": 260, "interval": "1d"},
                    timeout=7,
                )
            r.raise_for_status()
            payload = r.json()
            rows = _extract_candle_rows(payload)
            candles = _parse_candles(rows)
            if len(candles) >= min_candles:
                _candle_cache.put(key, {"candles": candles, "source": "PanWatch"})
                return candles, "PanWatch"
    except Exception as exc:
        logger.debug("OHLCV_PANWATCH_FAILED symbol=%s error=%s", key, type(exc).__name__)

    # Preserve the existing, explicitly limited Twelve Data fallback. The broad
    # fallback chain below always disables Twelve Data to avoid draining credits.
    if allow_twelve_fallback and not _twelve_data_quota_exhausted and (settings.twelve_data_api_key or settings.twelve_data_api_keys):
        try:
            async with asyncio.timeout(8):
                async with _twelvedata_fallback_semaphore:
                    r = await twelve_call(
                        client.get,
                        "https://api.twelvedata.com/time_series",
                        params={
                            "symbol": key,
                            "interval": "1day",
                            "outputsize": 260,
                            "apikey": settings.twelve_data_api_key,
                        },
                        timeout=7,
                    )
                r.raise_for_status()
                payload = r.json()
                candles = _parse_candles(payload.get("values", []))
                if len(candles) >= min_candles:
                    candles.reverse()
                    _candle_cache.put(key, {"candles": candles, "source": "Twelve Data"})
                    return candles, "Twelve Data"
        except Exception as exc:
            logger.debug("OHLCV_TWELVE_DATA_FAILED symbol=%s error=%s", key, type(exc).__name__)

    # Reuse the chart's existing fallback chain for Finnhub/FMP/Yahoo/Stooq.
    # Twelve Data is deliberately disabled here; its quota guard above remains
    # the only path that can spend credits.
    try:
        async with asyncio.timeout(22):
            history = await shared_ohlcv(
                key,
                days=260,
                interval="1d",
                min_candles=min_candles,
                allow_twelve_data=False,
                # The fast PanWatch attempt above already ran. Do not repeat the
                # same slow request; use a bounded fallback chain instead.
                # Yahoo is enabled only from the active-session radar path; the
                # holiday scanner never reaches this call.
                timeout_seconds=8,
                allow_yahoo=allow_yahoo,
                skip_panwatch=True,
            )
        fallback_candles = _parse_candles(history.get("candles") if isinstance(history, dict) else [])
        source = str(history.get("source") or "unavailable") if isinstance(history, dict) else "unavailable"
        if len(fallback_candles) >= min_candles:
            _candle_cache.put(key, {"candles": fallback_candles, "source": source})
            return fallback_candles, source
        diagnostic = history.get("diagnostic") if isinstance(history, dict) else None
        logger.warning(
            "OHLCV_INSUFFICIENT symbol=%s count=%d required=%d source=%s diagnostic=%s",
            key, len(fallback_candles), min_candles, source, diagnostic,
        )
        # Preserve observed partial candles and provider diagnostics instead of
        # collapsing a partial history into [] / unavailable. The classifier
        # still refuses to calculate a score until min_candles is met.
        if fallback_candles:
            source_label = source
            if diagnostic:
                source_label = f"{source}; diagnostics: {str(diagnostic)[:240]}"
            _candle_cache.put(key, {"candles": fallback_candles, "source": source_label})
            return fallback_candles, source_label
    except Exception as exc:
        logger.warning("OHLCV_SHARED_FALLBACK_FAILED symbol=%s error=%s detail=%s", key, type(exc).__name__, str(exc)[:180])

    _candle_cache.put(key, {"candles": [], "source": "unavailable"})
    return [], "unavailable"


_benchmark_cache = SmartMemory(_CANDLE_CACHE_TTL, max_items=8)

def _ema(values, period):
    if len(values) < period:
        return None
    k = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    for value in values[period:]:
        ema = value * k + ema * (1 - k)
    return ema


def _rsi_series(values, period=14):
    """Return RSI values aligned to the close series using Wilder smoothing."""
    if len(values) < period + 1:
        return [None] * len(values)
    out = [None] * len(values)
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period, len(gains)):
        avg_gain = ((avg_gain * (period - 1)) + gains[i]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[i]) / period
        out[i + 1] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return out


def _advanced_structure(candles):
    """Score recent HH/HL versus LH/LL market structure from observed OHLCV."""
    if len(candles) < 12:
        return {"trend": "غير واضح", "bullish": False, "bearish": False, "score": 0}
    recent = candles[-12:]
    highs = [x["high"] for x in recent]
    lows = [x["low"] for x in recent]
    hh = highs[-1] > max(highs[-5:-1])
    hl = lows[-1] > min(lows[-5:-1])
    lh = highs[-1] < max(highs[-5:-1])
    ll = lows[-1] < min(lows[-5:-1])
    if hh and hl:
        return {"trend": "صاعد HH/HL", "bullish": True, "bearish": False, "score": 15}
    if lh and ll:
        return {"trend": "هابط LH/LL", "bullish": False, "bearish": True, "score": 0}
    if hh or hl:
        return {"trend": "يميل للصعود", "bullish": True, "bearish": False, "score": 8}
    if lh or ll:
        return {"trend": "يميل للهبوط", "bullish": False, "bearish": True, "score": 2}
    return {"trend": "محايد", "bullish": False, "bearish": False, "score": 5}


def _fibonacci_context(candles, price, lookback=60):
    """Use the latest observed swing range; never invent a Fibonacci anchor."""
    rows = candles[-lookback:]
    if len(rows) < 20 or price <= 0:
        return {"valid": False, "zone": None, "level": None, "levels": {}, "score": 0}
    low = min(x["low"] for x in rows)
    high = max(x["high"] for x in rows)
    span = high - low
    if span <= 0:
        return {"valid": False, "zone": None, "level": None, "levels": {}, "score": 0}
    levels = {
        "0.382": high - span * 0.382,
        "0.500": high - span * 0.500,
        "0.618": high - span * 0.618,
    }
    nearest = min(levels.items(), key=lambda item: abs(price - item[1]))
    distance_pct = abs(price - nearest[1]) / price * 100
    zone = nearest[0] if distance_pct <= 2.5 else None
    return {
        "valid": True,
        "zone": zone,
        "level": round(nearest[1], 4),
        "distance_pct": round(distance_pct, 2),
        "levels": {k: round(v, 4) for k, v in levels.items()},
        "swing_low": round(low, 4),
        "swing_high": round(high, 4),
        "score": 10 if zone else (5 if distance_pct <= 5 else 0),
    }


def _fair_value_gap(candles, price, lookback=40):
    """Detect the latest unfilled bullish/bearish three-candle gap."""
    rows = candles[-lookback:]
    latest = None
    for i in range(2, len(rows)):
        left, right = rows[i - 2], rows[i]
        if right["low"] > left["high"]:
            latest = {
                "type": "bullish",
                "low": left["high"],
                "high": right["low"],
                "index": i,
            }
        elif right["high"] < left["low"]:
            latest = {
                "type": "bearish",
                "low": right["high"],
                "high": left["low"],
                "index": i,
            }
    if not latest:
        return {"found": False, "active": False, "type": None, "low": None, "high": None, "score": 0}

    gap_low, gap_high = latest["low"], latest["high"]
    if latest["type"] == "bullish":
        active = price >= gap_low * 0.995
        score = 10 if active and price <= gap_high * 1.08 else 5 if active else 0
    else:
        active = price <= gap_high * 1.005
        score = 0
    return {
        "found": True,
        "active": bool(active),
        "type": latest["type"],
        "low": round(gap_low, 4),
        "high": round(gap_high, 4),
        "score": score,
    }


def _rsi_divergence(candles, rsi_values, lookback=60):
    """Compare the two latest confirmed swing lows/highs with RSI."""
    rows = candles[-lookback:]
    rsis = rsi_values[-lookback:]
    lows, highs = [], []
    for i in range(2, len(rows) - 2):
        if rows[i]["low"] <= rows[i-1]["low"] and rows[i]["low"] <= rows[i-2]["low"] and rows[i]["low"] <= rows[i+1]["low"] and rows[i]["low"] <= rows[i+2]["low"]:
            if rsis[i] is not None:
                lows.append((i, rows[i]["low"], rsis[i]))
        if rows[i]["high"] >= rows[i-1]["high"] and rows[i]["high"] >= rows[i-2]["high"] and rows[i]["high"] >= rows[i+1]["high"] and rows[i]["high"] >= rows[i+2]["high"]:
            if rsis[i] is not None:
                highs.append((i, rows[i]["high"], rsis[i]))
    bullish = len(lows) >= 2 and lows[-1][1] < lows[-2][1] and lows[-1][2] > lows[-2][2]
    bearish = len(highs) >= 2 and highs[-1][1] > highs[-2][1] and highs[-1][2] < highs[-2][2]
    if bullish:
        state, score = "إيجابي", 10
    elif bearish:
        state, score = "سلبي", 0
    else:
        state, score = "محايد", 5
    return {"state": state, "bullish": bullish, "bearish": bearish, "score": score}


def _advanced_confirmation_score(*, structure, fibonacci, fvg, divergence, breakout_confirmed,
                                 rvol, rsi14, near_entry, resistance_distance_pct, breakout_room_pct):
    """Second-layer confirmation score; advisory until the final radar gate."""
    score = 0
    score += int(structure.get("score", 0))
    if breakout_confirmed:
        score += 15
    elif near_entry:
        score += 8
    if rvol >= 2.0:
        score += 15
    elif rvol >= 1.5:
        score += 10
    elif rvol >= 1.2:
        score += 5
    if rsi14 is not None:
        if 55 <= rsi14 <= 70:
            score += 10
        elif 50 <= rsi14 <= 75:
            score += 6
    if (
        (resistance_distance_pct is not None and 0 <= resistance_distance_pct <= 5)
        or (breakout_room_pct is not None and breakout_room_pct >= 3)
        or near_entry
    ):
        score += 10
    score += int(fibonacci.get("score", 0))
    score += int(fvg.get("score", 0))
    score += int(divergence.get("score", 0))
    return min(100, score)

def _rsi(values, period=14):
    if len(values) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(values)):
        delta = values[i] - values[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = ((avg_gain * (period - 1)) + gains[i]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))

def _power_trend_age(closes):
    if len(closes) < 205:
        return None
    states = []
    # Recalculate the three EMAs at each historical endpoint. This is deliberately
    # bounded to the last 30 sessions; it identifies when the current alignment began.
    start = max(200, len(closes) - 35)
    for end in range(start, len(closes) + 1):
        window = closes[:end]
        e20, e50, e200 = _ema(window, 20), _ema(window, 50), _ema(window, 200)
        states.append(bool(e20 is not None and e50 is not None and e200 is not None and e20 > e50 > e200))
    if not states[-1]:
        return 0
    age = 0
    for state in reversed(states):
        if not state:
            break
        age += 1
    return age

def _ordered_conditional_targets(price, atr, next_resistance):
    """Return bullish conditional targets in strict ascending order.

    A distant observed resistance may sit above the fixed 2.5-ATR projection.
    In that case the projection is not a valid second target and is omitted,
    rather than displayed below target 1.
    """
    price = _f(price, 0.0)
    atr = _f(atr, 0.0)
    resistance = _f(next_resistance, 0.0)
    target1 = resistance if resistance > price else (price + 1.5 * atr if atr > 0 else None)
    projected_target2 = price + 2.5 * atr if atr > 0 else None
    target2 = projected_target2 if (
        projected_target2 is not None
        and target1 is not None
        and projected_target2 > target1
    ) else None
    return target1, target2


def _complete_targets_from_classification(targets, classification, live_price):
    """Build a risk plan from observed levels or a clearly labelled ATR projection."""
    targets = dict(targets) if isinstance(targets, dict) else {}
    classification = classification if isinstance(classification, dict) else {}
    live_price = _f(live_price, 0.0)
    if live_price <= 0:
        targets.update({"status": "watch", "targets": [], "exit": 0})
        return targets, False, False

    plan = classification.get("conditional_plan")
    plan = plan if isinstance(plan, dict) else {}
    existing_levels = [
        _f(value, 0.0) for value in (targets.get("targets") or [])
        if _f(value, 0.0) > live_price * 1.001
    ]
    next_resistance = _f(classification.get("next_resistance"), 0.0)
    observed = existing_levels[:]
    if next_resistance > live_price * 1.001:
        observed.append(next_resistance)

    has_observed_target = bool(observed)
    if has_observed_target:
        target = min(observed)
        target_basis = "observed_resistance"
        target_basis_ar = "مقاومة فنية مرصودة"
    else:
        atr_pct = _f(classification.get("atr_pct"), 0.0)
        atr_amount = live_price * atr_pct / 100.0 if atr_pct > 0 else 0.0
        target_2 = _f(plan.get("target_2"), 0.0)
        target_1 = _f(plan.get("target_1"), 0.0)
        target = target_2 if target_2 > live_price * 1.001 else target_1
        if target <= live_price * 1.001 and atr_amount > 0:
            target = live_price + 2.5 * atr_amount
        target_basis = "atr_projection"
        target_basis_ar = "إسقاط سعري مشروط محسوب من ATR"

    plan_stop = _f(plan.get("stop_loss"), 0.0)
    existing_stop = _f(targets.get("exit"), 0.0)
    support = _f(classification.get("support"), 0.0)
    atr_pct = _f(classification.get("atr_pct"), 0.0)
    atr_amount = live_price * atr_pct / 100.0 if atr_pct > 0 else 0.0
    if 0 < plan_stop < live_price * 0.9925:
        stop = plan_stop
        stop_basis = "support_atr_buffer" if support > 0 else "atr_volatility"
        stop_basis_ar = "دعم مرصود مع هامش ATR" if support > 0 else "وقف تقلب محسوب من ATR"
    elif 0 < existing_stop < live_price * 0.9925:
        stop = existing_stop
        stop_basis = "observed_support"
        stop_basis_ar = "دعم فني مرصود"
    elif 0 < support < live_price * 0.9925 and atr_amount > 0:
        stop = support - 0.25 * atr_amount
        stop_basis = "support_atr_buffer"
        stop_basis_ar = "دعم مرصود مع هامش ATR"
    elif atr_amount > 0:
        stop = live_price - 1.5 * atr_amount
        stop_basis = "atr_volatility"
        stop_basis_ar = "وقف تقلب محسوب من ATR"
    else:
        stop = 0.0
        stop_basis = "unavailable"
        stop_basis_ar = "غير متاح"

    valid = bool(target > live_price * 1.001 and 0 < stop < live_price * 0.9925)
    if not valid:
        targets.update({
            "status": "watch", "targets": [], "exit": round(stop, 4) if stop > 0 else 0,
            "target_warning": "لم تتوفر مقاومة/إسقاط ATR ووقف صالحان معًا؛ تبقى مراقبة",
        })
        return targets, has_observed_target, False

    targets.update({
        "status": "ok", "targets": [round(target, 4)],
        "resistances": [round(target, 4)] if has_observed_target else [],
        "exit": round(stop, 4), "support": round(stop, 4),
        "target_basis": target_basis, "target_basis_ar": target_basis_ar,
        "stop_basis": stop_basis, "stop_basis_ar": stop_basis_ar,
        "method": "Observed swing levels" if has_observed_target else "Conditional ATR projection",
        "target_warning": None if has_observed_target else "الهدف إسقاط ATR مشروط وليس مقاومة مؤكدة",
    })
    return targets, has_observed_target, True


async def _benchmark_return(symbol="QQQ", lookback=20):
    key = symbol.upper()
    now = time.monotonic()
    cached = _benchmark_cache.get(key)
    if cached and cached[1].get("unavailable") and now - cached[0] < 90:
        return None, None
    if cached and now - cached[0] < _CANDLE_CACHE_TTL:
        candles = cached[1]["candles"]
    else:
        async with httpx.AsyncClient(timeout=min(settings.panwatch_timeout_seconds, 20)) as client:
            candles, source = await _get_analysis_candles(client, key, allow_twelve_fallback=False)
        if not candles:
            # Cache a short negative result: avoid repeating the same QQQ timeout for every candidate.
            _benchmark_cache.put(key, {"candles": [], "unavailable": True})
            return None, None
        _benchmark_cache.put(key, {"candles": candles})
    closes = [x["close"] for x in candles]
    if len(closes) <= lookback:
        return None, None
    return closes[-1] / closes[-1-lookback] - 1.0, key



def _trading_profile(*, price, atr_pct, rvol, power_trend, accumulation, breakout,
                     change_pct, chase_risk, distribution_risk, support, bearish_divergence):
    """Classify the trading style and risk from observed daily behavior only."""
    risk_score = 0
    reasons = []

    if atr_pct >= 10:
        risk_score += 4
        reasons.append("ATR مرتفع جدًا")
    elif atr_pct >= 7:
        risk_score += 3
        reasons.append("تذبذب سعري مرتفع")
    elif atr_pct >= 4:
        risk_score += 2
        reasons.append("تذبذب سعري متوسط")
    elif atr_pct >= 2:
        risk_score += 1

    if rvol >= 3:
        risk_score += 2
        reasons.append("RVOL مرتفع جدًا")
    elif rvol >= 2:
        risk_score += 1
        reasons.append("RVOL مرتفع")

    if price < 1:
        risk_score += 2
        reasons.append("سعر منخفض جدًا")
    elif price < 2:
        risk_score += 1
        reasons.append("سعر منخفض")

    if abs(change_pct) >= 10:
        risk_score += 2
        reasons.append("حركة يومية حادة")
    elif abs(change_pct) >= 6:
        risk_score += 1

    if chase_risk:
        risk_score += 2
        reasons.append("خطر مطاردة السعر")
    if distribution_risk:
        risk_score += 2
        reasons.append("إشارة توزيع محتملة")
    if bearish_divergence:
        risk_score += 1
        reasons.append("انحراف RSI سلبي")
    if support is None:
        risk_score += 1
        reasons.append("لا يوجد دعم قريب موثوق")

    risk_score = min(10, risk_score)
    if risk_score >= 9:
        risk_level = "مرتفع جدًا"
        risk_emoji = "🔴"
    elif risk_score >= 6:
        risk_level = "مرتفع"
        risk_emoji = "🟠"
    elif risk_score >= 3:
        risk_level = "متوسط"
        risk_emoji = "🟡"
    else:
        risk_level = "منخفض"
        risk_emoji = "🟢"

    # The style is descriptive: it tells the user how the stock currently behaves,
    # not whether it is personally suitable for their portfolio.
    if (
        atr_pct >= 7 or rvol >= 2.0 or price < 2 or abs(change_pct) >= 8
        or chase_risk or breakout and risk_score >= 6
    ):
        trading_style = "مضاربي"
        horizon = "من دقائق إلى عدة جلسات"
    elif (
        power_trend and atr_pct <= 6 and not distribution_risk
        and (accumulation or breakout or rvol >= 1.1)
    ):
        trading_style = "سوينق"
        horizon = "عدة أيام إلى عدة أسابيع"
    elif (
        power_trend and atr_pct <= 4 and rvol < 1.8
        and not chase_risk and not distribution_risk
    ):
        trading_style = "استثماري"
        horizon = "متوسط إلى طويل الأجل"
    else:
        trading_style = "سوينق"
        horizon = "عدة أيام إلى عدة أسابيع"

    if not reasons:
        reasons.append("تذبذب وسيولة ضمن النطاق الطبيعي للرصد")

    return {
        "trading_style": trading_style,
        "risk_level": risk_level,
        "risk_score": risk_score,
        "risk_emoji": risk_emoji,
        "risk_reasons": reasons[:5],
        "holding_horizon": horizon,
        "risk_note": "التصنيف وصفي مبني على التذبذب والحجم والبنية اليومية، وليس حكمًا على ملاءمة السهم لمحفظتك.",
    }



def _smart_levels_ict_confirmation(
    candles,
    price,
    rvol,
    rsi14,
    ema20,
    ema50,
    supports,
    resistances,
    breakout_info,
    patterns,
    structure,
    fibonacci,
    fvg,
    divergence,
):
    """SAS Smart Levels + ICT gate derived from the supplied TradingView logic.

    The gate replaces the previous broad SAS entry gate. It uses observed OHLCV:
    previous-close control, ADR exhaustion, dynamic step/levels, confluence,
    smart support/resistance structure, breakout quality, EMA direction and
    bearish invalidation. It does not fabricate intraday ORB data.
    """
    if len(candles) < 20 or price <= 0:
        return {"pass": False, "score": 0, "status": "بيانات غير كافية", "reasons": ["بيانات غير كافية"]}

    prev = candles[-2]
    control = prev["close"]
    prev_range = max(0.0, prev["high"] - prev["low"])
    adr_rows = candles[-6:-1]
    adr = sum(max(0.0, x["high"] - x["low"]) for x in adr_rows) / max(1, len(adr_rows))
    step = max(prev_range / 10.0, price * 0.006)
    call_level = control + step
    put_level = control - step

    used_range = max(x["high"] for x in candles[-1:]) - min(x["low"] for x in candles[-1:])
    # Daily approximation of ADR exhaustion; intraday ORB is handled separately
    # when 5m data is available after staging.
    day_range = candles[-1]["high"] - candles[-1]["low"]
    adr_pct = (day_range / adr * 100.0) if adr > 0 else 0.0
    adr_exhausted = adr_pct >= 90.0

    def near(level, pct=0.30):
        return level is not None and abs(price - level) <= step * pct

    nearest_support = max([x for x in supports if x < price], default=None)
    nearest_resistance = min([x for x in resistances if x > price], default=None)
    confluence = 0
    for lvl in (nearest_support, nearest_resistance, control, call_level, put_level):
        if near(lvl):
            confluence += 1
    for lvl in (fibonacci.get("level"), (fvg.get("low") if fvg.get("active") else None)):
        if near(lvl):
            confluence += 1

    ema_bull = bool(ema20 is not None and ema50 is not None and ema20 > ema50)
    structure_bull = bool(structure.get("bullish"))
    breakout_confirmed = bool(breakout_info.get("confirmed"))
    breakout_retest = bool(breakout_info.get("retest"))
    fake = bool(breakout_info.get("fake"))
    extension = breakout_info.get("extension_pct")
    room = breakout_info.get("room_pct")

    higher_lows = len(candles) >= 5 and all(
        candles[-i]["low"] >= candles[-i-1]["low"] * 0.995 for i in range(1, 5)
    )
    bullish_location = bool(price > control and (price >= call_level or near(nearest_support) or near(control)))
    bounce_setup = bool(
        bullish_location and higher_lows and ema_bull and rvol >= 1.15
        and not adr_exhausted
    )

    score = 0
    reasons = []
    if price > control:
        score += 10
        reasons.append("فوق الكنترول")
    if price >= call_level:
        score += 10
        reasons.append("فوق مستوى CALL")
    if ema_bull:
        score += 10
        reasons.append("EMA 20/50 إيجابي")
    if structure_bull:
        score += 10
        reasons.append("بنية HH/HL")
    if rvol >= 2.0:
        score += 15
        reasons.append(f"RVOL {rvol:.1f}x قوي")
    elif rvol >= 1.5:
        score += 10
        reasons.append(f"RVOL {rvol:.1f}x")
    elif rvol >= 1.15:
        score += 5
    if rsi14 is not None:
        if 55 <= rsi14 <= 70:
            score += 10
            reasons.append(f"RSI {rsi14:.1f} ضمن النطاق")
        elif 50 <= rsi14 <= 75:
            score += 5
        else:
            score -= 8
    if confluence >= 2:
        score += 10
        reasons.append(f"توافق مستويات {confluence}")
    elif confluence == 1:
        score += 5
    if breakout_confirmed:
        score += 15
        reasons.append("اختراق مؤكد")
        if breakout_retest:
            score += 5
            reasons.append("إعادة اختبار ناجحة")
    elif bounce_setup:
        score += 12
        reasons.append("ارتداد من بنية دعم")
    if extension is not None and extension <= 8:
        score += 5
    if room is not None and room >= 3:
        score += 5

    hard_blocks = []
    if fake:
        hard_blocks.append("اختراق وهمي")

    # ADR exhaustion normally blocks late entries. Permit only a narrowly
    # defined high-quality confirmed breakout: strong score, healthy RSI/RVOL,
    # limited extension, sufficient room, and no fake/bearish-divergence signal.
    # This avoids suppressing every strong breakout solely because the daily
    # range is near ADR, without weakening the general exhaustion protection.
    strong_breakout_despite_adr = bool(
        breakout_confirmed
        and score >= 70
        and rsi14 is not None
        and 50 <= rsi14 <= 70
        and rvol >= 1.5
        and extension is not None
        and extension <= 8
        and room is not None
        and room >= 3
        and not fake
        and not divergence.get("bearish")
    )
    if adr_exhausted and not (breakout_retest or strong_breakout_despite_adr):
        hard_blocks.append("إنهاك ADR")
    if patterns.get("head_shoulders") and patterns.get("head_shoulders_neckline") and price < patterns["head_shoulders_neckline"] * 0.995:
        hard_blocks.append("رأس وكتفين هابط")
    if divergence.get("bearish") and not breakout_confirmed:
        hard_blocks.append("انحراف RSI سلبي")
    # لا نرفض تلقائياً الاختراق المؤكد أو الارتداد البنيوي لمجرد أن RVOL
    # أقل من 1.0x؛ نُبقي شرط الحجم الصارم للحالات التي لا تملك تأكيداً مستقلاً.
    if rvol < 1.0 and not (breakout_confirmed or bounce_setup):
        hard_blocks.append("حجم غير كافٍ")
    if not (breakout_confirmed or bounce_setup or (price > control and ema_bull and structure_bull)):
        hard_blocks.append("لا توجد بنية دخول واضحة")

    passed = score >= 62 and not hard_blocks
    status = "تأكيد قوي" if passed and score >= 75 else "تأكيد" if passed else "مراقبة/مرفوض"
    if hard_blocks:
        reasons.extend(["حظر: " + x for x in hard_blocks])

    return {
        "pass": passed,
        "score": max(0, min(100, score)),
        "status": status,
        "reasons": reasons,
        "control": round(control, 4),
        "step": round(step, 4),
        "call_level": round(call_level, 4),
        "put_level": round(put_level, 4),
        "adr": round(adr, 4),
        "adr_pct": round(adr_pct, 2),
        "adr_exhausted": adr_exhausted,
        "confluence": confluence,
        "breakout_confirmed": breakout_confirmed,
        "breakout_retest": breakout_retest,
        "bounce_setup": bounce_setup,
    }


async def classify_sas(
    symbol: str,
    quote: dict | None = None,
    allow_twelve_fallback: bool = False,
    allow_yahoo: bool = False,
):
    async with httpx.AsyncClient(timeout=min(settings.panwatch_timeout_seconds, 30)) as client:
        candles, data_source = await _get_analysis_candles(
            client,
            symbol,
            allow_twelve_fallback,
            min_candles=60,
            allow_yahoo=allow_yahoo,
        )

    # لا نجعل توفر 205 شمعة شرطًا لإسقاط فرصة حديثة؛ نستخدم الحد الأدنى
    # اللازم لـ RSI/البنية/الدعم والمقاومة، وتبقى EMA200 اختيارية عند نقص التاريخ.
    if len(candles) < 60:
        # Keep the classification response schema stable even when providers
        # return too little history. Older cache/UI code expects these fields;
        # omitting them made a valid "insufficient data" result look like an
        # empty or stale classification and triggered the generic error panel.
        return {
            "behavior": "غير قابل للتقييم",
            "type": "غير محدد",
            "emoji": "⚪",
            "score": None,
            "quality_score": None,
            "stars": None,
            "star_rating": "☆☆☆☆☆",
            "quality_checks": {
                "daily_candles": {
                    "pass": False,
                    "value": len(candles),
                    "required": 60,
                    "reason": "عدد الشموع اليومية غير كافٍ لحساب التقييم بثقة",
                },
                "data_source": {
                    "pass": False,
                    "value": data_source,
                    "reason": "تعذر تأكيد كفاية البيانات من المصدر",
                },
            },
            "conditional_plan": {},
            "trading_style": None,
            "risk_level": "غير محدد",
            "risk_score": None,
            "risk_emoji": "⚠️",
            "risk_reasons": ["بيانات الشموع غير كافية"],
            "holding_horizon": None,
            "quality_data_available": False,
            "quality_error": f"insufficient_daily_candles:{len(candles)}",
            "recommendation": "غير قابل للتقييم — بيانات الشموع غير كافية؛ أعد المحاولة بعد تحديث البيانات.",
            "pass": False,
            "reason": f"بيانات غير كافية من PanWatch وTwelve Data ({len(candles)}/60 شمعة)",
            "data_source": data_source,
        }

    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]
    price = closes[-1]
    change_pct = _f((quote or {}).get("change_pct"))
    ema20 = _ema(closes, 20)
    ema50 = _ema(closes, 50)
    ema200 = _ema(closes, 200)
    rsi14 = _rsi(closes, 14)
    power_trend = bool(ema20 is not None and ema50 is not None and ema200 is not None and ema20 > ema50 > ema200)
    power_trend_age = _power_trend_age(closes) if power_trend else 0
    avg_vol20 = sum(volumes[-20:]) / 20 if any(volumes[-20:]) else 0
    rvol = volumes[-1] / avg_vol20 if avg_vol20 else 0

    returns = []
    trs = []
    for i in range(1, len(candles)):
        prev, cur = candles[i-1], candles[i]
        if prev["close"]:
            returns.append(abs(cur["close"] / prev["close"] - 1))
        trs.append(max(
            cur["high"] - cur["low"],
            abs(cur["high"] - prev["close"]),
            abs(cur["low"] - prev["close"]),
        ))
    atr14 = sum(trs[-14:]) / min(14, len(trs))
    atr_pct = atr14 / price if price else 1

    sma20 = sum(closes[-20:]) / 20
    sma50 = sum(closes[-50:]) / 50

    supports, resistances = _local_levels(candles)
    support = max([x for x in supports if x < price], default=None)
    resistance = min([x for x in resistances if x > price], default=None)
    breakout_info = _analyze_breakout(candles, price, rvol, resistances)
    breakout_level = breakout_info["level"]
    next_resistance = breakout_info["next_resistance"]

    max_30d = max(closes[-30:])
    min_30d = min(closes[-30:])
    former_runner = min_30d > 0 and (max_30d / min_30d - 1) >= 1.00

    recent = candles[-10:]
    higher_lows = all(
        recent[i]["low"] >= recent[i-1]["low"] * 0.995
        for i in range(1, len(recent))
    )
    ranges = [x["high"] - x["low"] for x in recent]
    compression = sum(ranges[-3:]) / 3 <= (sum(ranges) / len(ranges)) * 0.85
    prior_sell_vol = sum(x["volume"] for x in candles[-20:-10]) / 10
    recent_sell_vol = sum(x["volume"] for x in recent if x["close"] < x["open"]) / max(
        1, sum(1 for x in recent if x["close"] < x["open"])
    )
    selling_dry = recent_sell_vol < prior_sell_vol if prior_sell_vol else False
    accumulation = support is not None and _near(support, price, 0.06) and higher_lows and (compression or selling_dry)

    lows = [c["low"] for c in candles[-40:]]
    mid = len(lows) // 2
    left_low = min(lows[:mid])
    right_low = min(lows[mid:])
    neckline = max(c["high"] for c in candles[-40:] if c["low"] not in (left_low, right_low))
    w_pattern = abs(left_low - right_low) / max(price, 0.0001) <= 0.10 and price >= neckline * 0.995

    sweep = False
    if support is not None:
        last = candles[-1]
        prev = candles[-2]
        sweep = prev["low"] < support and last["close"] > support

    # المقاومة القادمة فوق السعر ليست مستوى الاختراق؛ مستوى الاختراق هو آخر مقاومة
    # تاريخية تحت السعر. هذا يمنع التعارض القديم الذي جعل breakout شبه مستحيل.
    breakout = bool(breakout_level and breakout_info["close_above"])
    breakout_confirmed = bool(breakout_info["confirmed"])
    breakout_retest = bool(breakout_info["retest"])
    breakout_fake = bool(breakout_info["fake"])
    breakout_extension_pct = breakout_info["extension_pct"]
    breakout_room_pct = breakout_info["room_pct"]

    # Relative strength: compare the stock with QQQ when the benchmark is available.
    # تعطل QQQ أو مزود البيانات المرجعي يجب ألا يعطل محرك SAS الفني للسهم نفسه.
    try:
        benchmark_return, benchmark_symbol = await _benchmark_return("QQQ", 20)
    except Exception:
        benchmark_return, benchmark_symbol = None, "QQQ (unavailable)"
    stock_return_20 = (price / closes[-21] - 1.0) if len(closes) > 21 and closes[-21] else None
    relative_strength = (
        stock_return_20 - benchmark_return
        if stock_return_20 is not None and benchmark_return is not None else None
    )

    # "Near entry" is evidence-based: distance to EMA20 or to a real nearby resistance.
    distance_from_ema20_pct = ((price / ema20) - 1.0) * 100.0 if ema20 else None
    resistance_distance_pct = ((resistance / price) - 1.0) * 100.0 if resistance and price else None
    near_entry = bool(
        (distance_from_ema20_pct is not None and 0 <= distance_from_ema20_pct <= 8.0)
        or (resistance_distance_pct is not None and 0 <= resistance_distance_pct <= 5.0)
        or (breakout_confirmed and breakout_extension_pct is not None and breakout_extension_pct <= 8.0)
    )

    # استراتيجية SAS: لا نطارد الحركة المتأخرة.
    # إذا ارتفع السهم بقوة وهو بعيد عن دعم واضح، لا يمر للرادار حتى لو كان RVOL مرتفعاً.
    late_chase = change_pct >= 20 and support is not None and not _near(support, price, 0.08)

    momentum = (
        rvol >= 2.0 and change_pct >= 3.0 and
        not late_chase and
        (breakout or (support is not None and _near(support, price, 0.08)))
    )

    old_high = max(c["high"] for c in candles[-30:-5])
    fill_gap = (
        change_pct > 3 and price < old_high and
        sma20 >= sma50 * 0.98 and rvol >= 1.2 and
        support is not None
    )

    structure = _advanced_structure(candles)
    rsi_values = _rsi_series(closes, 14)
    fibonacci = _fibonacci_context(candles, price)
    fvg = _fair_value_gap(candles, price)
    divergence = _rsi_divergence(candles, rsi_values)

    patterns = _detect_chart_patterns(candles, price, rvol)
    double_bottom_confirmed = patterns["double_bottom_confirmed"]
    inverse_hs_confirmed = patterns["inverse_hs_confirmed"]

    distribution_risk = rvol >= 2.5 and abs(change_pct) < 1.5

    advanced_score = _advanced_confirmation_score(
        structure=structure,
        fibonacci=fibonacci,
        fvg=fvg,
        divergence=divergence,
        breakout_confirmed=breakout_confirmed,
        rvol=rvol,
        rsi14=rsi14,
        near_entry=near_entry,
        resistance_distance_pct=resistance_distance_pct,
        breakout_room_pct=breakout_room_pct,
    )
    accumulation_hint = bool((quote or {}).get("accumulation_signal"))
    # التأكيد المتقدم طبقة ترجيح وليست بوابة صلبة؛ حتى لا تتعارض
    # Market Structure/Fibonacci/FVG/RSI مع اكتشاف التجميع أو بداية الحركة.
    # الرفض الصريح يقتصر على تناقض هابط قوي، بينما الدرجة تحدد قوة التأكيد.
    advanced_hard_block = bool(
        (divergence.get("bearish") and not breakout_confirmed)
        or (accumulation_hint and distribution_risk)
    )
    if breakout_confirmed:
        advanced_min_score = 30
    elif accumulation_hint and accumulation:
        advanced_min_score = 30
    elif rvol >= 1.20 and change_pct >= 1.5:
        advanced_min_score = 30
    else:
        advanced_min_score = 35
    advanced_confirmation_pass = bool(
        not advanced_hard_block and advanced_score >= advanced_min_score
    )
    advanced_confirmation_status = (
        "حظر هابط قوي"
        if advanced_hard_block
        else "تأكيد قوي"
        if advanced_score >= 50
        else "تأكيد جيد"
        if advanced_score >= advanced_min_score
        else "تأكيد مبكر/ضعيف — لا يُسقط الفرصة وحده"
    )
    bearish_head_shoulders = patterns["head_shoulders"] and (
        patterns["head_shoulders_neckline"] is not None
        and price < patterns["head_shoulders_neckline"] * 0.995
    )

    # Early Breakout score: exactly 100 points.
    # Trend 25 | Momentum 20 | Volume 20 | Relative Strength 15 |
    # Breakout Quality 15 | Risk 5.
    trend_score = 25 if power_trend else 0

    if rsi14 is None:
        momentum_score = 0
    elif 55 <= rsi14 <= 70:
        momentum_score = 20
    elif 50 <= rsi14 < 55 or 70 < rsi14 <= 73:
        momentum_score = 10
    else:
        momentum_score = 0

    if rvol >= 2.5:
        volume_score = 20
    elif rvol >= 2.0:
        volume_score = 18
    elif rvol >= 1.5:
        volume_score = 15
    else:
        volume_score = 0

    if relative_strength is None:
        relative_strength_score = 0
    elif relative_strength >= 0.10:
        relative_strength_score = 15
    elif relative_strength >= 0.05:
        relative_strength_score = 12
    elif relative_strength > 0:
        relative_strength_score = 8
    else:
        relative_strength_score = 0

    if breakout and rvol >= 1.5:
        breakout_quality_score = 15
    elif resistance_distance_pct is not None and 0 <= resistance_distance_pct <= 5 and rvol >= 1.5:
        breakout_quality_score = 12
    elif near_entry and accumulation:
        breakout_quality_score = 8
    else:
        breakout_quality_score = 0

    risk_score = 0
    if support is not None and price > support:
        support_distance_pct = (price - support) / price * 100
        if 3 <= support_distance_pct <= 10:
            risk_score = 5
        elif 1 <= support_distance_pct < 3 or 10 < support_distance_pct <= 12:
            risk_score = 3

    early_timing = bool(power_trend and 1 <= power_trend_age <= 5)
    # عمر الاتجاه وحده ليس مطاردة؛ المطاردة تُقاس بالامتداد السعري/RSI.
    # هذا يسمح باختراق مؤكد داخل اتجاه قائم بدل استبعاده تلقائيًا.
    chase_risk = bool(
        (distance_from_ema20_pct is not None and distance_from_ema20_pct > 8)
        or (rsi14 is not None and rsi14 > 73)
        or (breakout_confirmed and breakout_extension_pct is not None and breakout_extension_pct > 8)
    )

    trading_profile = _trading_profile(
        price=price,
        atr_pct=atr_pct * 100,
        rvol=rvol,
        power_trend=power_trend,
        accumulation=accumulation,
        breakout=breakout,
        change_pct=change_pct,
        chase_risk=chase_risk,
        distribution_risk=distribution_risk,
        support=support,
        bearish_divergence=bool(divergence.get("bearish")),
    )

    score = trend_score + momentum_score + volume_score + relative_strength_score + breakout_quality_score + risk_score

    # البوابة الجديدة: Smart Levels + ICT.
    # شروط الدخول القديمة (Early SAS / Breakout القديمة) لم تعد بوابة قبول.
    smart_gate = _smart_levels_ict_confirmation(
        candles=candles,
        price=price,
        rvol=rvol,
        rsi14=rsi14,
        ema20=ema20,
        ema50=ema50,
        supports=supports,
        resistances=resistances,
        breakout_info=breakout_info,
        patterns=patterns,
        structure=structure,
        fibonacci=fibonacci,
        fvg=fvg,
        divergence=divergence,
    )
    strategy_pass = bool(smart_gate["pass"])
    early_setup_pass = bool(smart_gate["bounce_setup"])
    breakout_pass = bool(smart_gate["breakout_confirmed"] and smart_gate["pass"])
    core_pass = strategy_pass

    breakout_reject_reasons = []
    if breakout_confirmed and not breakout_pass:
        if not (48 <= (rsi14 or 0) <= 75):
            breakout_reject_reasons.append("RSI خارج 48-75")
        if rvol < 1.5:
            breakout_reject_reasons.append("RVOL أقل من 1.5x")
        if not (power_trend or sma20 >= sma50 * 0.98 or accumulation):
            breakout_reject_reasons.append("البنية/الاتجاه غير كافٍ")
        if distribution_risk:
            breakout_reject_reasons.append("مخاطر توزيع")
        if bearish_head_shoulders:
            breakout_reject_reasons.append("رأس وكتفين هابط")
        if breakout_room_pct is not None and breakout_room_pct < 3.0:
            breakout_reject_reasons.append("المساحة السعرية أقل من 3%")

    # قيم افتراضية دفاعية قبل بناء الوصف؛ لا تغيّر شروط المرور أو النتيجة.
    behavior, stock_type, emoji = "غير واضح", "غير واضح", "⚪"

    # وصف ثابت للاتجاه/نوع الحركة؛ هذه القيم كانت تُستخدم في التقرير
    # دون أن يتم تعريفها، ما كان يوقف تحليل المرشحين بالكامل.
    if power_trend and breakout:
        behavior, stock_type, emoji = "اتجاه صاعد مع اختراق", "اختراق مبكر", "🟢"
    elif power_trend and accumulation:
        behavior, stock_type, emoji = "اتجاه صاعد مع تجميع", "تجميع مبكر", "🟢"
    elif power_trend:
        behavior, stock_type, emoji = "اتجاه صاعد", "زخم صاعد", "🟢"
    elif accumulation:
        behavior, stock_type, emoji = "تجميع", "تجميع تحت المراقبة", "🟡"
    elif breakout:
        behavior, stock_type, emoji = "اختراق", "اختراق تحت المراقبة", "🟡"
    else:
        behavior, stock_type, emoji = "غير واضح", "غير واضح", "⚪"

    evidence = []
    if power_trend:
        evidence.append(f"Power Trend ON — العمر {power_trend_age} جلسة")
    if rsi14 is not None:
        evidence.append(f"RSI {rsi14:.1f}")
    if former_runner:
        evidence.append("سلوك سابق قوي")
    if rvol >= 1.5:
        evidence.append(f"RVOL {rvol:.1f}x")
    if accumulation:
        evidence.append("تجميع قرب دعم")
    if sweep:
        evidence.append("استرداد بعد سحب سيولة")
    if breakout:
        evidence.append("تجاوز مقاومة")
    if breakout_confirmed:
        evidence.append("اختراق مؤكد: إغلاق + فوليوم + استمرار")
    if breakout_retest:
        evidence.append("إعادة اختبار ناجحة")
    if breakout_fake:
        evidence.append("⚠️ اختراق وهمي محتمل")
    if w_pattern:
        evidence.append("نموذج W")
    if patterns["double_bottom"]:
        evidence.append("قاع مزدوج مؤكد باختراق خط العنق" if double_bottom_confirmed else "قاع مزدوج تحت المراقبة")
    if patterns["inverse_head_shoulders"]:
        evidence.append("رأس وكتفين مقلوب مؤكد باختراق خط العنق" if inverse_hs_confirmed else "رأس وكتفين مقلوب تحت المراقبة")
    if bearish_head_shoulders:
        evidence.append("⚠️ رأس وكتفين هابط مؤكد")
    if fill_gap:
        evidence.append("مناطق هبوط/فجوة سابقة")
    if distribution_risk:
        evidence.append("⚠️ فوليوم مرتفع بدون تقدم واضح")

    # Unified stock-quality assessment: transparent five-star rating and
    # conditional trade plan derived only from observed OHLCV/indicator values.
    # A missing critical input caps the rating and blocks actionable wording.
    quality_score = max(0, min(100, int(round(
        score * 0.55
        + advanced_score * 0.25
        + (20 if strategy_pass else 0)
    ))))
    critical_data_ok = bool(
        len(candles) >= 60 and price > 0 and atr14 > 0
        and data_source not in ("unavailable", "")
    )
    if not critical_data_ok:
        quality_score = None
    stars = max(0, min(5, int(quality_score // 20))) if quality_score is not None else None
    star_rating = ("★" * stars) + ("☆" * (5 - stars)) if stars is not None else None

    quality_checks = {
        "daily_candles": {"pass": len(candles) >= 60, "value": len(candles), "required": 60},
        "trend_ema20_50_200": {"pass": power_trend, "value": "صاعد" if power_trend else "غير مكتمل"},
        "rsi_55_70": {"pass": rsi14 is not None and 55 <= rsi14 <= 70, "value": round(rsi14, 2) if rsi14 is not None else None},
        "relative_volume_1_5": {"pass": rvol >= 1.5, "value": round(rvol, 2)},
        "relative_strength_vs_qqq": {"pass": relative_strength is not None and relative_strength > 0, "value": round(relative_strength * 100, 2) if relative_strength is not None else None},
        "breakout_confirmed": {"pass": breakout_confirmed, "value": breakout_level},
        "accumulation": {"pass": accumulation, "value": accumulation},
        "liquidity_distribution_risk": {"pass": not distribution_risk, "value": distribution_risk},
        "bearish_structure": {"pass": not (bearish_head_shoulders or bool(divergence.get("bearish"))), "value": bool(bearish_head_shoulders or divergence.get("bearish"))},
        "entry_not_chasing": {"pass": not chase_risk, "value": chase_risk},
        "risk_reward": {"pass": bool(smart_gate.get("risk_reward_pass", False)), "value": smart_gate.get("risk_reward")},
        "data_source": {"pass": critical_data_ok, "value": data_source},
    }

    # Conditional plan: levels are scenarios, not guaranteed forecasts.
    stop_level = None
    if support is not None and support < price:
        stop_level = support - (0.25 * atr14)
    elif atr14 > 0:
        stop_level = price - (1.5 * atr14)
    breakout_trigger = breakout_level if breakout_level and breakout_level > price else None
    target1, target2 = _ordered_conditional_targets(price, atr14, next_resistance)
    # Never expose a stop at/above entry or targets at/below entry.
    if stop_level is not None and stop_level >= price:
        stop_level = None
    conditional_plan = {
        "status": ("انتظار اختراق وإغلاق فوق المستوى" if breakout_trigger else ("مراقبة قرب الدعم" if support is not None else "لا توجد نقطة دخول موثوقة")) if critical_data_ok else "متوقف — البيانات غير مكتملة",
        "trigger_level": round(breakout_trigger, 4) if critical_data_ok and breakout_trigger else None,
        "confirmation": "إغلاق شمعة فوق المقاومة مع RVOL ≥ 1.5x، ويفضل نجاح إعادة الاختبار" if critical_data_ok else None,
        "stop_loss": round(stop_level, 4) if critical_data_ok and stop_level and stop_level > 0 else None,
        "target_1": round(target1, 4) if critical_data_ok and target1 and target1 > price else None,
        "target_2": round(target2, 4) if critical_data_ok and target2 and target2 > price else None,
        "basis": "مستويات الدعم/المقاومة وATR المحسوبة من الشموع اليومية",
        "warning": "سيناريو مشروط وليس توصية مضمونة؛ يُلغى السيناريو إذا فقد السعر البنية أو أغلق دون الوقف",
    }
    recommendation = (
        "مرشح إيجابي مشروط بعد تأكيد الاختراق"
        if critical_data_ok and strategy_pass and breakout_confirmed and not chase_risk
        else "مراقبة فقط — لا دخول قبل تحقق الشروط"
    )
    if not critical_data_ok:
        recommendation = "غير قابل للتقييم: بيانات الشموع غير كافية أو مصدرها غير موثوق"

    return {
        "quality_data_available": critical_data_ok,
        "quality_error": None if critical_data_ok else f"critical_market_data_unavailable:{len(candles)}",
        "quality_score": quality_score,
        "star_rating": star_rating,
        "stars": stars,
        "quality_checks": quality_checks,
        "conditional_plan": conditional_plan,
        "recommendation": recommendation,
        "analysis_disclaimer": "تحليل تعليمي مبني على البيانات المتاحة وليس توصية استثمارية شخصية. الأهداف والوقف احتمالية وغير مضمونة، وقرار التداول وإدارة المخاطر مسؤولية المتداول.",
        "behavior": behavior,
        "type": stock_type,
        "emoji": emoji,
        "trading_style": trading_profile["trading_style"],
        "risk_level": trading_profile["risk_level"] if critical_data_ok else "غير قابل للتقييم",
        "risk_score": trading_profile["risk_score"] if critical_data_ok else None,
        "risk_emoji": trading_profile["risk_emoji"],
        "risk_reasons": trading_profile["risk_reasons"],
        "holding_horizon": trading_profile["holding_horizon"],
        "risk_note": trading_profile["risk_note"],
        "score": score,
        "pass": core_pass,
        "reason": " + ".join(evidence) if evidence else "بيانات فنية صالحة؛ لا توجد ملاحظة استراتيجية إضافية",
        "rvol": round(rvol, 2),
        "ema20": round(ema20, 4) if ema20 is not None else None,
        "ema50": round(ema50, 4) if ema50 is not None else None,
        "ema200": round(ema200, 4) if ema200 is not None else None,
        "power_trend": power_trend,
        "power_trend_age": power_trend_age,
        "rsi14": round(rsi14, 2) if rsi14 is not None else None,
        "relative_strength": round(relative_strength * 100, 2) if relative_strength is not None else None,
        "relative_strength_benchmark": benchmark_symbol,
        "distance_from_ema20_pct": round(distance_from_ema20_pct, 2) if distance_from_ema20_pct is not None else None,
        "resistance_distance_pct": round(resistance_distance_pct, 2) if resistance_distance_pct is not None else None,
        "near_entry": near_entry,
        "early_timing": early_timing,
        "chase_risk": chase_risk,
        "breakout_level": round(breakout_level, 4) if breakout_level is not None else None,
        "next_resistance": round(next_resistance, 4) if next_resistance is not None else None,
        "breakout_confirmed": breakout_confirmed,
        "breakout_retest": breakout_retest,
        "breakout_fake": breakout_fake,
        "breakout_extension_pct": breakout_extension_pct,
        "breakout_room_pct": breakout_room_pct,
        "sma20_above_sma50": bool(sma20 >= sma50 * 0.98),
        "early_setup_pass": early_setup_pass,
        "breakout_pass": breakout_pass,
        "breakout_reject_reasons": breakout_reject_reasons,
        "strategy_pass": strategy_pass,
        "smart_levels_ict": smart_gate,
        "smart_levels_score": smart_gate["score"],
        "smart_levels_status": smart_gate["status"],
        "score_breakdown": {
            "trend": trend_score,
            "momentum": momentum_score,
            "volume": volume_score,
            "relative_strength": relative_strength_score,
            "breakout_quality": breakout_quality_score,
            "risk": risk_score,
        },
        "advanced_confirmation_score": advanced_score,
        "advanced_confirmation_pass": advanced_confirmation_pass,
        "market_structure": structure.get("trend"),
        "market_structure_bullish": bool(structure.get("bullish")),
        "market_structure_bearish": bool(structure.get("bearish")),
        "fibonacci": fibonacci,
        "fvg": fvg,
        "rsi_divergence": divergence,
        "atr_pct": round(atr_pct * 100, 2),
        "support": round(support, 4) if support else None,
        "resistance": round(resistance, 4) if resistance else None,
        "former_runner": former_runner,
        "accumulation": accumulation,
        "sweep": sweep,
        "breakout": breakout,
        "w_pattern": w_pattern,
        "fill_gap": fill_gap,
        "double_bottom": patterns["double_bottom"],
        "double_bottom_confirmed": double_bottom_confirmed,
        "double_bottom_neckline": round(patterns["double_bottom_neckline"], 4) if patterns["double_bottom_neckline"] else None,
        "inverse_head_shoulders": patterns["inverse_head_shoulders"],
        "inverse_hs_confirmed": inverse_hs_confirmed,
        "inverse_hs_neckline": round(patterns["inverse_hs_neckline"], 4) if patterns["inverse_hs_neckline"] else None,
        "head_shoulders": patterns["head_shoulders"],
        "head_shoulders_neckline": round(patterns["head_shoulders_neckline"], 4) if patterns["head_shoulders_neckline"] else None,
        "bearish_head_shoulders": bearish_head_shoulders,
        "distribution_risk": distribution_risk,
        "late_chase": late_chase,
        "data_source": data_source,
        "data_note": "Float/Short Available/Reverse Split/Level 2 وVWAP اللحظي تحتاج مصدر بيانات مباشر؛ لا يتم اختلاقها. نوع السهم تصنيف وصفي للرصد مبني على الزخم والتذبذب والحجم والبنية اليومية، وليس حكماً على ملاءمة السهم للمستثمر.",

    }




_INTRADAY_CACHE_TTL = 3600
_intraday_cache = SmartMemory(_INTRADAY_CACHE_TTL, max_items=96)

def _calc_intraday_liquidity(candles):
    rows = _parse_candles(candles)
    if len(rows) < 12:
        return None
    vols = [max(0.0, x["volume"]) for x in rows]
    closes = [x["close"] for x in rows]
    pv = sum(((x["high"] + x["low"] + x["close"]) / 3) * max(0.0, x["volume"]) for x in rows)
    total_vol = sum(vols)
    vwap = pv / total_vol if total_vol else None

    baseline = sum(vols[-21:-1]) / max(1, len(vols[-21:-1]))
    rvol = vols[-1] / baseline if baseline else 0.0
    last5 = sum(vols[-5:])
    prev5 = sum(vols[-10:-5])
    acceleration = last5 / prev5 if prev5 else 0.0

    up_vol = down_vol = 0.0
    signed = 0.0
    for i, row in enumerate(rows):
        prev_close = rows[i-1]["close"] if i else row["open"]
        if row["close"] >= prev_close:
            up_vol += row["volume"]
            signed += row["volume"]
        else:
            down_vol += row["volume"]
            signed -= row["volume"]
    buy_pressure = (up_vol / (up_vol + down_vol) * 100) if (up_vol + down_vol) else None
    cvd_direction = "صاعد" if signed > 0 else ("هابط" if signed < 0 else "محايد")

    return {
        "vwap": round(vwap, 4) if vwap else None,
        "intraday_rvol": round(rvol, 2),
        "volume_acceleration": round(acceleration, 2),
        "volume_spike": round((vols[-1] / baseline), 2) if baseline else 0.0,
        "buy_pressure": round(buy_pressure, 1) if buy_pressure is not None else None,
        "cvd_direction": cvd_direction,
        "bars": len(rows),
        "source": "Twelve Data 5m",
        "data_note": "ضغط الشراء وCVD مؤشرات حجمية تقريبية وليست Level 2/Order Book."
    }

async def _get_intraday_liquidity(symbols):
    global _twelve_data_quota_exhausted
    symbols = [str(x).upper().strip() for x in symbols if x]
    symbols = list(dict.fromkeys(symbols))[:20]
    if not symbols or not (settings.twelve_data_api_key or settings.twelve_data_api_keys):
        return {}
    now = time.monotonic()
    out, missing = {}, []
    for symbol in symbols:
        cached = _intraday_cache.get(symbol)
        if cached and now - cached[0] < _INTRADAY_CACHE_TTL:
            out[symbol] = cached[1]
        else:
            missing.append(symbol)
    if not missing or _twelve_data_quota_exhausted:
        return out

    # طلب دفعة واحدة فقط للدورة بدل طلب مستقل لكل سهم.
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await twelve_call(client.get, "https://api.twelvedata.com/time_series",
                params={
                    "symbol": ",".join(missing),
                    "interval": "5min",
                    "outputsize": 60,
                    "apikey": settings.twelve_data_api_key,
                    "prepost": "true",
                },
            )
            r.raise_for_status()
            payload = r.json()
    except Exception:
        return out

    for symbol in missing:
        data = payload.get(symbol) if isinstance(payload, dict) else None
        values = data.get("values", []) if isinstance(data, dict) else []
        if values:
            values = list(reversed(values))
            metrics = _calc_intraday_liquidity(values)
        else:
            metrics = None
        _intraday_cache.put(symbol, metrics)
        out[symbol] = metrics
    return out



async def discover_market_movers():
    """Return verified US-equity movers independently of the SAS confirmation gate."""
    source_names = ("nasdaq", "openterminal", "twelvedata", "panwatch", "licensed", "finviz")
    async with httpx.AsyncClient(timeout=min(float(settings.panwatch_timeout_seconds), 10.0)) as client:
        # The movers panel has its own $0.30–$15 universe; do not inherit
        # the strategy scanner's narrower $0.30–$6 candidate range.
        results = await asyncio.gather(
            _discover_us_exchanges(client, 0.30, 15.00),
            _discover_openterminal(client, 0.30, 15.00),
            _discover_twelvedata(client, 0.30, 15.00),
            _discover_panwatch(client, 0.30, 15.00),
            _discover_licensed_market_data(client, 0.30, 15.00),
            _discover_finviz_speculative(client),
            return_exceptions=True,
        )
    merged = {}
    for source_name, rows in zip(source_names, results):
        if isinstance(rows, Exception):
            logger.warning("MARKET_MOVERS_SOURCE_FAILED source=%s error=%s", source_name, type(rows).__name__)
            continue
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            exchange = _normalize_exchange(row.get("exchange") or row.get("mic_code"))
            # Some adapters are explicitly US-scoped but omit the listing venue.
            # Keep those as US rather than discarding valid American equity movers.
            if exchange not in ALLOWED_EXCHANGES and exchange != "US":
                continue
            symbol = "".join(str(row.get("symbol") or "").upper().split())
            name = str(row.get("name") or row.get("company") or "").strip()
            price = _f(row.get("price"), 0)
            change = _f(row.get("change_pct"), float("nan"))
            volume = _f(row.get("volume"), 0)
            if not symbol or _is_excluded_security(row) or not (0.30 <= price <= 15.00):
                continue
            if not (change == change) or change in (float("inf"), float("-inf")) or change == 0:
                continue
            if volume <= 0:
                continue
            previous = merged.get(symbol)
            item = {"symbol": symbol, "name": name or symbol, "price": price, "change_pct": round(change, 4),
                    "volume": volume, "exchange": exchange, "source": row.get("source") or source_name}
            # Prefer the record with the strongest reported volume when providers overlap.
            if previous is None or item["volume"] > previous["volume"]:
                merged[symbol] = item
    rows = list(merged.values())
    gainers = sorted((x for x in rows if x["change_pct"] > 0), key=lambda x: x["change_pct"], reverse=True)[:8]
    losers = sorted((x for x in rows if x["change_pct"] < 0), key=lambda x: x["change_pct"])[:8]
    return {"available": bool(rows), "assets": gainers + losers, "gainers": gainers, "losers": losers,
            "price_min": 0.30, "price_max": 15.00, "market_session": "US",
            "market_scope": "NASDAQ+NYSE+AMEX+US-scoped feeds",
            "source": "market_data_providers",
            "message_ar": None if rows else "لم تصل بيانات حركة موثوقة للأسهم الأمريكية ضمن نطاق 0.30–15 دولارًا. تحقق من اتصال مزودي بيانات السوق."}


async def scan_us_low_price_stocks(force_refresh: bool = False, progress_callback=None):
    """Scan the US low-price radar, optionally reporting real stage progress."""
    def report_progress(stage, message, done=None, total=None):
        if not callable(progress_callback):
            return
        payload = {"stage": stage, "message_ar": message}
        if done is not None:
            payload["done"] = int(done)
        if total is not None:
            payload["total"] = int(total)
        try:
            progress_callback(payload)
        except Exception as exc:
            logger.debug("RADAR_PROGRESS_CALLBACK_FAILED error=%s", type(exc).__name__)

    # الطلب اليدوي من Mini App يبدأ دورة رصد جديدة فعلًا ولا يعتمد على
    # مؤشرات اللحظي المخزنة من الدورة السابقة.
    if force_refresh:
        _intraday_cache.clear()
        logger.info("RADAR_FORCE_REFRESH requested: intraday cache cleared")
    # لا نعيد ضبط حالة استنفاد الحصة كل 30 دقيقة؛ عند 429 يتوقف Twelve Data
    # حتى إعادة تشغيل الخدمة، بينما يستمر الرادار بالمصادر الأساسية.
    report_progress("discovering", "نجمع الأسهم الأمريكية النشطة ونتحقق من بيانات السوق…", 0, 0)
    candidates = await discover_low_price_stocks()
    results = []
    diagnostics = []
    breakout_diagnostics = []
    risk_reward_diagnostics = []
    candidate_count = len(candidates)
    # تشخيص مراحل الفلترة فقط؛ لا يغيّر شروط استراتيجية SAS أو نتيجة الرصد.
    filter_counts = {
        "classify_checked": 0,
        "sas_core_pass": 0,
        "sas_power_trend": 0,
        "sas_early_timing": 0,
        "sas_rsi_55_70": 0,
        "sas_rvol_1_5": 0,
        "sas_near_entry": 0,
        "sas_no_distribution": 0,
        "sas_no_bearish_hs": 0,
        "sas_no_chase": 0,
        "momentum_accumulation_candidates": 0,
        "momentum_movement_candidates": 0,
        "momentum_breakout_candidates": 0,
        "momentum_rvol_pass": 0,
        "sas_breakout_confirmed": 0,
        "sas_breakout_retest": 0,
        "sas_breakout_reject_rsi": 0,
        "sas_breakout_reject_chase": 0,
        "sas_breakout_reject_distribution": 0,
        "sas_breakout_reject_bearish_hs": 0,
        "sas_breakout_reject_structure": 0,
        "sas_breakout_reject_room": 0,
        "sas_breakout_reject_other": 0,
        "sas_breakout_reject_total": 0,
        "sas_strategy_pass": 0,
        "liquidity_pass": 0,
        "targets_pass": 0,
        "conditional_plan_pass": 0,
        "live_levels_pass": 0,
        "risk_reward_checked": 0,
        "risk_reward_pass": 0,
        "risk_reward_warning": 0,
        "final_pass": 0,
        "watch_candidates": 0,
        "advanced_warnings": 0,
    }

    # Top Gainers + RVOL 10 أيام هي بوابة الرادار، ثم السيولة والأهداف/الوقف وR:R.
    shortlist = sorted(
        candidates,
        key=lambda x: (float(x.get("momentum_rvol_10d") or 0), float(x.get("change_pct") or 0)),
        reverse=True,
    )[:180]
    analyzed_count = 0
    report_progress(
        "analyzing",
        f"تم تجهيز {len(shortlist)} مرشحًا؛ نبدأ التحليل الفني والتأكيد…",
        0,
        len(shortlist),
    )

    earnings_events = await earnings_calendar_window(5)
    earnings_by_symbol = {}
    for event in earnings_events or []:
        if not isinstance(event, dict):
            continue
        event_symbol = str(event.get("symbol") or "").upper().strip()
        if event_symbol:
            earnings_by_symbol[event_symbol] = {
                "date": event.get("date"),
                "hour": event.get("hour"),
                "eps_estimate": event.get("epsEstimate"),
                "revenue_estimate": event.get("revenueEstimate"),
            }

    # Keep the radar responsive: analyze the staged shortlist concurrently.
    # A modest increase from 16 to 20 overlaps provider latency without changing
    # candidate ordering, scoring thresholds, or the shortlist size.
    semaphore = asyncio.Semaphore(20)
    # Twelve Data fallback is deliberately limited per cycle to preserve
    # the daily API allowance across the full trading day.
    twelve_fallback_symbols = {
        str(row.get("symbol") or "").upper()
        for row in shortlist[:min(settings.twelve_data_scan_fallback_symbols, 3)]
        if row.get("symbol")
    }

    async def analyze_candidate(row):
        nonlocal analyzed_count
        symbol = str(row.get("symbol") or "").upper()
        async with semaphore:
            try:
                classification = await classify_sas(
                    symbol,
                    row,
                    allow_twelve_fallback=symbol in twelve_fallback_symbols,
                    # This candidate was admitted by the active-session momentum
                    # scan. Keep Yahoo disabled by default for holiday/manual paths.
                    allow_yahoo=bool(row.get("momentum_session_verified")),
                )
                filter_counts["classify_checked"] += 1
                # عدّ شروط SAS الفردية لتحديد نقطة الاختناق، دون تغيير pass.
                if row.get("momentum_section") == "accumulation":
                    filter_counts["momentum_accumulation_candidates"] += 1
                elif row.get("momentum_section") == "movement":
                    filter_counts["momentum_movement_candidates"] += 1
                elif row.get("momentum_section") == "breakout":
                    filter_counts["momentum_breakout_candidates"] += 1
                if row.get("momentum_rvol_10d") is not None:
                    filter_counts["momentum_rvol_pass"] += 1
                if classification.get("power_trend"):
                    filter_counts["sas_power_trend"] += 1
                if classification.get("early_timing"):
                    filter_counts["sas_early_timing"] += 1
                rsi_value = _f(classification.get("rsi14"), 0)
                if 55 <= rsi_value <= 70:
                    filter_counts["sas_rsi_55_70"] += 1
                if _f(classification.get("rvol"), 0) >= 1.5:
                    filter_counts["sas_rvol_1_5"] += 1
                if classification.get("near_entry"):
                    filter_counts["sas_near_entry"] += 1
                if not classification.get("distribution_risk"):
                    filter_counts["sas_no_distribution"] += 1
                if not classification.get("head_shoulders") or classification.get("price", 0) >= 0:
                    # bearish_head_shoulders غير معاد كحقل مستقل؛ نستنتجه من سبب/حقول التصنيف أدناه.
                    if "⚠️ رأس وكتفين هابط مؤكد" not in str(classification.get("reason") or ""):
                        filter_counts["sas_no_bearish_hs"] += 1
                if not classification.get("chase_risk"):
                    filter_counts["sas_no_chase"] += 1
                if classification.get("breakout_confirmed"):
                    filter_counts["sas_breakout_confirmed"] += 1
                if classification.get("breakout_retest"):
                    filter_counts["sas_breakout_retest"] += 1

                # تشخيص مستقل للاختراقات المؤكدة: نريد معرفة الشرط الذي
                # أسقط كل حالة قبل تعديل الاستراتيجية نفسها.
                if classification.get("breakout_confirmed"):
                    reject_reasons = []
                    rsi_value = _f(classification.get("rsi14"), 0)
                    if not (48 <= rsi_value <= 75):
                        reject_reasons.append("rsi")
                    if classification.get("distribution_risk"):
                        reject_reasons.append("distribution")
                    if classification.get("bearish_head_shoulders"):
                        reject_reasons.append("bearish_hs")
                    structure_ok = bool(
                        classification.get("power_trend")
                        or classification.get("sma20_above_sma50")
                        or classification.get("accumulation")
                    )
                    if not structure_ok:
                        reject_reasons.append("structure")
                    room = classification.get("breakout_room_pct")
                    if room is not None and room < 3.0:
                        reject_reasons.append("room")

                    breakout_diagnostics.append({
                        "symbol": symbol,
                        "price": round(_f(classification.get("price") or row.get("price")), 4),
                        "rsi": classification.get("rsi14"),
                        "rvol": classification.get("rvol"),
                        "breakout_level": classification.get("breakout_level"),
                        "next_resistance": classification.get("next_resistance"),
                        "extension_pct": classification.get("breakout_extension_pct"),
                        "room_pct": classification.get("breakout_room_pct"),
                        "retest": bool(classification.get("breakout_retest")),
                        "chase": bool(classification.get("chase_risk")),
                        "distribution": bool(classification.get("distribution_risk")),
                        "bearish_hs": bool(classification.get("bearish_head_shoulders")),
                        "structure_ok": structure_ok,
                        "breakout_pass": bool(classification.get("breakout_pass")),
                        "strategy_pass": bool(classification.get("strategy_pass")),
                        "reject_reasons": reject_reasons,
                    })
                    if reject_reasons:
                        filter_counts["sas_breakout_reject_total"] += 1
                        for reason in reject_reasons:
                            key = {
                                "rsi": "sas_breakout_reject_rsi",
                                "chase": "sas_breakout_reject_chase",
                                "distribution": "sas_breakout_reject_distribution",
                                "bearish_hs": "sas_breakout_reject_bearish_hs",
                                "structure": "sas_breakout_reject_structure",
                                "room": "sas_breakout_reject_room",
                            }.get(reason)
                            if key:
                                filter_counts[key] += 1
                    else:
                        # إذا لم يطابق أي سبب معروف، نسجلها كسبب غير مصنف.
                        # لا نغيّر نتيجة strategy_pass؛ هذا عداد تشخيصي فقط.
                        if not classification.get("breakout_pass"):
                            filter_counts["sas_breakout_reject_other"] += 1

                if classification.get("strategy_pass"):
                    filter_counts["sas_strategy_pass"] += 1
                if classification.get("pass"):
                    filter_counts["sas_core_pass"] += 1
                if not classification.get("pass"):
                    smart_gate = classification.get("smart_levels_ict") or {}
                    return None, {
                        "symbol": symbol,
                        "exchange": row.get("exchange"),
                        "status": "filtered",
                        "reason": classification.get("reason"),
                        "data_source": classification.get("data_source"),
                        # Diagnostic evidence only: does not change pass/fail decisions.
                        "price": row.get("live_price") or row.get("price"),
                        "change_pct": row.get("live_change_pct") if row.get("live_change_pct") is not None else row.get("change_pct"),
                        "volume": row.get("volume"),
                        "momentum_section": row.get("momentum_section"),
                        "momentum_rvol_10d": row.get("momentum_rvol_10d"),
                        "momentum_rvol_threshold": row.get("momentum_rvol_threshold"),
                        "score": classification.get("score"),
                        "rsi14": classification.get("rsi14"),
                        "rvol": classification.get("rvol"),
                        "strategy_pass": classification.get("strategy_pass"),
                        "power_trend": classification.get("power_trend"),
                        "early_timing": classification.get("early_timing"),
                        "near_entry": classification.get("near_entry"),
                        "chase_risk": classification.get("chase_risk"),
                        "distribution_risk": classification.get("distribution_risk"),
                        "breakout_confirmed": classification.get("breakout_confirmed"),
                        "breakout_retest": classification.get("breakout_retest"),
                        "breakout_fake": classification.get("breakout_fake"),
                        "smart_levels_score": classification.get("smart_levels_score"),
                        "smart_levels_status": classification.get("smart_levels_status"),
                        "smart_levels_reasons": smart_gate.get("reasons"),
                        "score_breakdown": classification.get("score_breakdown"),
                    }

                # التأكيد المتقدم لا يعمل كحاجز ثانٍ فوق بوابة SAS الأساسية.
                # إذا كانت الإشارة الأساسية صالحة، نستخدم التأكيد لرفع/خفض الثقة
                # فقط. الحظر الحقيقي يُترك للتناقضات الهابطة القوية.
                # التأكيد المتقدم أصبح درجة ثقة لا بوابة حذف.
                # نحتفظ بالتناقض الهابط كتحذير حتى لا نخفي فرصة مبكرة بسبب مؤشر ثانوي.
                advanced_warning = classification.get("advanced_confirmation_status") == "حظر هابط قوي"

                # فلترة السيولة: بعد بوابة SAS الأساسية، نتحقق من التداول النقدي الفعلي
                # وحجمًا متوافقًا مع الحركة. لا توجد هنا بوابة Strategy قديمة.
                entry_price = _f(row.get("price"), 0)
                daily_volume = _f(row.get("volume"), 0)
                dollar_volume = entry_price * daily_volume
                daily_rvol = _f(classification.get("rvol"), 0)
                # لا نسقط الفرصة المبكرة بسبب RVOL أقل من 0.80 وحده.
                # نستخدم بوابة متدرجة: السيولة النقدية + حركة السعر + تأكيد مستقل.
                # هذا يحافظ على الحماية من الأسهم الوهمية ويمنع فقدان الانطلاقة المبكرة.
                change_pct = _f(row.get("change_pct"), 0)
                intraday_confirmation = bool(classification.get("intraday_confirmation"))
                breakout_confirmed = bool(classification.get("breakout_confirmed"))
                accumulation = bool(row.get("accumulation_signal") or classification.get("accumulation"))
                fib_zone = bool((classification.get("fibonacci") or {}).get("zone"))
                strong_early_move = (
                    change_pct >= 1.0
                    and dollar_volume >= 2_000_000
                    and daily_rvol >= 0.50
                )
                independent_confirmation = sum([
                    intraday_confirmation,
                    breakout_confirmed,
                    accumulation,
                    fib_zone,
                    daily_rvol >= 1.0,
                ]) >= 2
                if (
                    entry_price <= 0
                    or daily_volume <= 0
                    or dollar_volume < MIN_DAILY_DOLLAR_VOLUME
                    or (
                        daily_rvol < 0.50
                        and not independent_confirmation
                    )
                    or (
                        daily_rvol < 0.80
                        and not strong_early_move
                        and not independent_confirmation
                        and not accumulation
                    )
                ):
                    return None, {
                        "symbol": symbol,
                        "exchange": row.get("exchange"),
                        "status": "filtered",
                        "reason": "سيولة/RVOL غير كافية لتأكيد الفرصة",
                        "data_source": classification.get("data_source"),
                    }

                classification["dollar_volume"] = round(dollar_volume, 2)
                classification["liquidity_quality"] = "مقبولة"
                filter_counts["liquidity_pass"] += 1

                # الأهداف والأخبار مستقلان ويمكن جلبهما بالتوازي.
                # لا نطلب Twelve Data quote لكل سهم مقبول؛ مصدر الاكتشاف
                # يحمل السعر/التغير بالفعل، واستدعاء quote الجماعي يسبب 429
                # ويمنع الإشارة من الوصول للقناة. نستخدم quote فقط إذا لم
                # يتوفر سعر صالح من بيانات الاكتشاف.
                targets, news = await asyncio.gather(
                    technical_targets(symbol),
                    company_news(symbol, days=2),
                )

                # الهدف الفني لا يسقط المرشح من التحليل؛ نكمل خطة مشروطة من
                # المقاومة/الدعم المرصودين أو من ATR المحسوب داخل تصنيف SAS.
                live_price = _f(row.get("live_price"), 0)
                if live_price <= 0:
                    live_price = _f(row.get("price"), 0)

                live_change = row.get("live_change_pct")
                if live_change is None:
                    live_change = row.get("change_pct")

                live_source = row.get("live_price_source") or row.get("source") or "scan data"
                targets, has_confirmed_target, has_trade_plan = _complete_targets_from_classification(
                    targets, classification, live_price
                )
                # A breakout that has already escaped the configured price band
                # is visible to the radar, but is not issued a chase-style entry,
                # target, or stop plan. Keep it watch-only until a fresh setup forms.
                if row.get("gap_watch_only"):
                    targets = {
                        "status": "watch",
                        "targets": [],
                        "exit": None,
                        "target_basis": "مراقبة اختراق خارج نطاق السعر الأساسي؛ لا توجد خطة تداول معتمدة",
                        "stop_basis": None,
                    }
                    has_confirmed_target = False
                    has_trade_plan = False
                if has_confirmed_target:
                    filter_counts["targets_pass"] += 1
                elif has_trade_plan:
                    filter_counts["conditional_plan_pass"] = filter_counts.get("conditional_plan_pass", 0) + 1

                filter_counts["live_levels_pass"] += 1
                filter_counts["watch_candidates"] = filter_counts.get("watch_candidates", 0) + (0 if has_trade_plan else 1)
                if advanced_warning:
                    filter_counts["advanced_warnings"] = filter_counts.get("advanced_warnings", 0) + 1

                # fallback وحيد عند الحاجة فقط.
                if live_price <= 0:
                    try:
                        live = await quote(symbol)
                        live_price = _f(live.get("price"), 0)
                        live_change = live.get("change_pct") if live.get("change_pct") is not None else live_change
                        live_source = live.get("source") or "Twelve Data"
                    except Exception:
                        pass

                # لا نرسل إشارة إذا كان الهدف الأول لا يعوض المخاطرة بوضوح.
                # هذا لا يصنع هدفًا جديدًا؛ يستخدم فقط المستويات المرصودة مسبقًا.
                if live_price > 0 and isinstance(targets, dict):
                    first_target = _f((targets.get("targets") or [0])[0], 0)
                    stop = _f(targets.get("exit"), 0)
                    risk = live_price - stop
                    reward = first_target - live_price
                    risk_reward = (reward / risk) if risk > 0 and reward > 0 else 0
                    risk_reward_diagnostics.append({
                        "symbol": symbol,
                        "price": round(live_price, 4),
                        "target1": round(first_target, 4),
                        "stop": round(stop, 4),
                        "risk": round(risk, 4),
                        "reward": round(reward, 4),
                        "risk_reward": round(risk_reward, 4),
                        "passed": risk_reward >= 1.5,
                    })
                    logger.info(
                        "Risk/reward diagnostic: %s | price=%.4f target1=%.4f stop=%.4f risk=%.4f reward=%.4f rr=%.4f",
                        symbol,
                        live_price,
                        first_target,
                        stop,
                        risk,
                        reward,
                        risk_reward,
                    )
                    # R:R is informational here, not a rejection gate.
                    # Keep a qualifying opportunity in the radar and expose
                    # low R:R as a warning in the user-facing report.
                    targets["risk_reward"] = round(risk_reward, 2)
                    targets["risk_reward_threshold"] = 1.5
                    targets["risk_reward_warning"] = risk_reward < 1.5
                    filter_counts["risk_reward_checked"] += 1
                    if risk_reward >= 1.5:
                        filter_counts["risk_reward_pass"] += 1
                    else:
                        filter_counts["risk_reward_warning"] += 1

                # البوابة النهائية تفصل بين "المراقبة" و"الفرصة المؤكدة":
                # لا نحذف المرشح المبكر إذا كان ناقصًا هدفًا/R:R فقط؛ يبقى للمراقبة.
                # لكن لا يسمح له بالوصول للقناة أو قائمة الفرص المؤكدة حتى تكتمل الشروط.
                final_target_levels = targets.get("targets") if isinstance(targets, dict) else []
                final_target_levels = final_target_levels if isinstance(final_target_levels, list) else []
                final_target = _f(final_target_levels[0], 0) if final_target_levels else 0
                final_stop = _f(targets.get("exit"), 0) if isinstance(targets, dict) else 0
                final_rr = _f(targets.get("risk_reward"), 0) if isinstance(targets, dict) else 0
                final_target_ok = bool(
                    isinstance(targets, dict)
                    and targets.get("status") == "ok"
                    and final_target > live_price > final_stop > 0
                )
                final_live_ok = bool(
                    live_price > 0
                    and live_source
                    and str(live_source).lower() not in {"unavailable", "scan data"}
                )
                final_strategy_ok = bool(classification.get("strategy_pass"))
                # R:R تحذير توضيحي وليس شرط رفض مستقلًا؛ الهدف الفني والسعر الحي
                # والاستراتيجية تبقى شروطًا إلزامية للتأكيد.

                # شروط أساسية: إذا فشلت الاستراتيجية أو السعر الحي، لا تعتبر
                # مراقبة قابلة للتحول؛ أما نقص الهدف الفني فيبقي السهم تحت المراقبة.
                hard_failures = []
                if not final_strategy_ok:
                    hard_failures.append("لم تجتز استراتيجية SAS")
                if not final_live_ok:
                    hard_failures.append("لا يوجد سعر حي موثوق")

                if hard_failures:
                    filter_counts["watch_candidates"] += 1
                    return None, {
                        "symbol": symbol,
                        "exchange": row.get("exchange"),
                        "status": "filtered",
                        "reason": "؛ ".join(hard_failures),
                        "data_source": live_source or classification.get("data_source"),
                    }

                # المرشح المبكر يبقى محفوظًا للمراقبة، ونسبة R:R المنخفضة تظهر كتحذير.
                confirmation_ready = bool(final_target_ok) and not bool(row.get("gap_watch_only"))
                classification["confirmation_ready"] = confirmation_ready
                classification["opportunity_status"] = (
                    "confirmed" if confirmation_ready else "watch"
                )
                if not confirmation_ready:
                    filter_counts["watch_candidates"] += 1

                filter_counts["final_pass"] += 1
                earnings_warning = earnings_by_symbol.get(symbol)
                # حالة شروط الرادار الفعلية التي اجتازها السهم.
                # هذه بيانات مشتقة من الفلاتر المستخدمة فعليًا، وليست تقييمًا إنشائيًا.
                momentum_section = str(row.get("momentum_section") or "").lower()
                momentum_label = (
                    "اختراق خارج النطاق — مراقبة فقط"
                    if row.get("gap_watch_only")
                    else "تجميع"
                    if momentum_section == "accumulation"
                    else "حركة"
                    if momentum_section == "movement"
                    else "اختراق قريب"
                    if momentum_section == "breakout"
                    else "غير محدد"
                )
                momentum_threshold = _f(row.get("momentum_rvol_threshold"), 0)
                momentum_rvol = _f(row.get("momentum_rvol_10d"), 0)
                radar_checks = {
                    "momentum": True,
                    "momentum_label": momentum_label,
                    "momentum_rvol": round(momentum_rvol, 2) if momentum_rvol else None,
                    "momentum_rvol_threshold": round(momentum_threshold, 2) if momentum_threshold else None,
                    "sas_core": bool(classification.get("pass")),
                    "liquidity": True,
                    "rvol": daily_rvol >= 1.0,
                    "target": bool(has_trade_plan),
                    "target_status": ("مقاومة فنية مرصودة" if has_confirmed_target else "خطة مشروطة وفق ATR" if has_trade_plan else "مراقبة — لا توجد خطة سعرية مكتملة"),
                    "target_basis": targets.get("target_basis"),
                    "stop_basis": targets.get("stop_basis"),
                    "live_levels": True,
                    "no_distribution": not bool(classification.get("distribution_risk")),
                    "no_bearish_hs": not bool(classification.get("bearish_head_shoulders")),
                    "no_chase": not bool(classification.get("chase_risk")),
                    "advanced_confirmation": bool(classification.get("advanced_confirmation_pass")),
                    "advanced_confirmation_status": classification.get("advanced_confirmation_status"),
                    "advanced_confirmation_score": classification.get("advanced_confirmation_score"),
                    "market_structure": classification.get("market_structure"),
                    "fibonacci_zone": (classification.get("fibonacci") or {}).get("zone"),
                    "fvg": (classification.get("fvg") or {}).get("type") if (classification.get("fvg") or {}).get("active") else None,
                    "rsi_divergence": (classification.get("rsi_divergence") or {}).get("state"),
                    "risk_reward": round(_f(targets.get("risk_reward"), 0), 2) if isinstance(targets, dict) and targets.get("risk_reward") is not None else None,
                    "risk_reward_warning": bool(isinstance(targets, dict) and targets.get("risk_reward_warning")),
                    "advanced_warning": bool(advanced_warning),
                }

                result_row = {
                    **row,
                    "symbol": symbol,
                    "earnings_warning": earnings_warning,
                    "earnings_within_5_days": bool(earnings_warning),
                    "exchange": _normalize_exchange(row.get("exchange")),
                    "classification": classification,
                    "targets": targets,
                    "catalyst": bool(news),
                    "news_count": len(news) if isinstance(news, list) else 0,
                    "catalyst_news": select_catalyst(news),
                    "catalyst_score": (score_catalyst(news) or {}).get("score", 0),
                    "catalyst_signal": score_catalyst(news) or None,
                    "news_items": [
                        {
                            "headline": str(item.get("headline") or "").strip(),
                            "source": str(item.get("source") or "Finnhub").strip(),
                            "url": str(item.get("url") or "").strip(),
                            "datetime": item.get("datetime"),
                            "summary": str(item.get("summary") or "").strip()[:800],
                        }
                        for item in (news or [])[:max(1, settings.ai_max_news)]
                        if isinstance(item, dict) and str(item.get("headline") or "").strip()
                    ],
                    "live_price": live_price if live_price > 0 else None,
                    "live_change_pct": live_change,
                    "live_price_source": live_source,
                    "radar_checks": radar_checks,
                    "radar_tier": "confirmed" if has_trade_plan and not advanced_warning else "watch",
                }

                if live_price > 0:
                    result_row["price"] = live_price
                if live_change is not None:
                    result_row["change_pct"] = live_change

                return (result_row, None)
            except Exception as exc:
                return None, {
                    "symbol": symbol,
                    "exchange": row.get("exchange"),
                    "status": "error",
                    "reason": f"{type(exc).__name__}: {exc}",
                }
            finally:
                analyzed_count += 1
                if (
                    analyzed_count == 1
                    or analyzed_count % 5 == 0
                    or analyzed_count >= len(shortlist)
                ):
                    report_progress(
                        "analyzing",
                        f"التحليل الفني: {analyzed_count} من {len(shortlist)} مرشحًا",
                        analyzed_count,
                        len(shortlist),
                    )

    # Optional PerpEquities context is fetched in parallel. It never blocks or filters
    # the radar, and contract metrics never replace spot price / stock liquidity.
    perp_context_task = asyncio.create_task(
        get_equity_perpetuals([str(row.get("symbol") or "") for row in shortlist])
    )
    analyzed = await asyncio.gather(
        *(analyze_candidate(row) for row in shortlist),
        return_exceptions=False,
    )
    report_progress(
        "finalizing",
        "اكتمل التحليل الأولي؛ نراجع النتائج والمستويات النهائية…",
        len(shortlist),
        len(shortlist),
    )
    perp_contexts = {}
    if perp_context_task.done() and not perp_context_task.cancelled():
        try:
            perp_contexts = perp_context_task.result()
        except Exception:
            perp_contexts = {}

    for result, diagnostic in analyzed:
        if result:
            context = perp_contexts.get(str(result.get("symbol") or "").upper())
            if context:
                result["perpequities_context"] = {
                    "symbol": context.get("symbol"),
                    "reference_price": context.get("reference_price"),
                    "change_24h_fraction": context.get("change_24h_fraction"),
                    "volume_24h_usd": context.get("volume_24h_usd"),
                    "open_interest_usd": context.get("open_interest_usd"),
                    "live_markets": context.get("live_markets"),
                    "fresh_live_markets": context.get("fresh_live_markets"),
                    "market_data_at": context.get("market_data_at"),
                    "source": "PerpEquities",
                    "source_url": context.get("source_url"),
                    "is_contract_context_only": True,
                }
            results.append(result)
        if diagnostic:
            diagnostics.append(diagnostic)

    # Intraday is a confirmation bonus for the very best candidates only.
    # We deliberately do not request intraday data for the whole shortlist.
    results.sort(
        key=lambda x: (
            int((x.get("classification") or {}).get("score") or 0),
            float((x.get("classification") or {}).get("rvol") or 0),
            float(x.get("change_pct") or 0),
        ),
        reverse=True,
    )
    intraday_symbols = [x.get("symbol") for x in results[:settings.twelve_data_intraday_symbols]]
    intraday = await _get_intraday_liquidity(intraday_symbols)
    for item in results:
        metrics = intraday.get(str(item.get("symbol") or "").upper())
        if metrics:
            item["intraday"] = metrics
            buy_pressure = _f(metrics.get("buy_pressure"), 0)
            acceleration = _f(metrics.get("volume_acceleration"), 0)
            item["classification"]["intraday_confirmation"] = bool(
                buy_pressure >= 55 and acceleration >= 1.05 and metrics.get("cvd_direction") == "صاعد"
            )
        else:
            item["classification"]["intraday_confirmation"] = False

    def _opening_opportunity_score(item):
        cls = item.get("classification") or {}
        price = _f(item.get("live_price") or item.get("price"), 0)
        volume = _f(item.get("volume"), 0)
        change = _f(item.get("live_change_pct") if item.get("live_change_pct") is not None else item.get("change_pct"), 0)
        rvol = _f(cls.get("rvol"), 0)
        dollar_volume = price * volume
        fib_score = _f((cls.get("fibonacci") or {}).get("score"), 0)
        structure_score = _f(cls.get("advanced_confirmation_score"), 0)
        intraday_bonus = 20 if bool(cls.get("intraday_confirmation")) else 0
        liquidity_points = min(25, max(0, dollar_volume / 2_000_000 * 5))
        volume_points = min(25, max(0, (rvol - 0.8) * 12))
        move_points = min(20, max(0, change * 1.5))
        fib_points = min(10, max(0, fib_score))
        structure_points = min(10, max(0, structure_score / 10))
        price_points = 5 if 0.50 <= price <= 10 else 2
        catalyst_score = _f(item.get("catalyst_score"), 0)
        catalyst_points = min(20, max(0, (catalyst_score - 40) / 3))
        return intraday_bonus + liquidity_points + volume_points + move_points + fib_points + structure_points + price_points + catalyst_points

    for item in results:
        item["opening_opportunity_score"] = round(_opening_opportunity_score(item), 1)

    results.sort(
        key=lambda x: (
            _f(x.get("opening_opportunity_score"), 0),
            1 if (x.get("classification") or {}).get("intraday_confirmation") else 0,
            _f(x.get("live_change_pct") if x.get("live_change_pct") is not None else x.get("change_pct"), 0),
            _f((x.get("classification") or {}).get("rvol"), 0),
        ),
        reverse=True,
    )
    # momentum_section describes behavior; market_cap determines small/large.
    small = [
        x for x in results
        if _f(x.get("market_cap"), 0) < MOMENTUM_LARGE_MIN_MARKET_CAP
    ][:MAX_SECTION_RESULTS]
    large = [
        x for x in results
        if _f(x.get("market_cap"), 0) >= MOMENTUM_LARGE_MIN_MARKET_CAP
    ][:MAX_SECTION_RESULTS]
    results = small + large
    filtered = [x for x in diagnostics if x.get("status") == "filtered"]
    errors = [x for x in diagnostics if x.get("status") == "error"]
    discovery_diagnostics = dict(_last_discovery_diagnostics or {})
    discovery_source_errors = discovery_diagnostics.get("source_errors") or {}
    total_errors = len(errors) + len(discovery_source_errors)

    report_progress("completed", "اكتملت مراحل الرصد وتحليل النتائج.", 1, 1)
    return {
        "stocks": results,
        "momentum_sections": {"small": small, "large": large},
        "diagnostics": {
            "candidates": candidate_count,
            "shortlist": len(shortlist),
            "passed": len(results),
            "filtered": len(filtered),
            "errors": total_errors,
            # Preserve every rejection reason for audit; diagnostic payload only.
            "filtered_examples": [
                {key: value for key, value in x.items() if value is not None}
                for x in filtered
            ],
            "error_examples": [
                {"symbol": x.get("symbol"), "reason": x.get("reason")}
                for x in errors[:10]
            ],
            "passed_examples": [x.get("symbol") for x in results[:20]],
            "breakout_diagnostics": sorted(
                breakout_diagnostics,
                key=lambda x: (
                    len(x.get("reject_reasons") or []),
                    float(x.get("rvol") or 0),
                ),
                reverse=True,
            ),
            "risk_reward_diagnostics": sorted(
                risk_reward_diagnostics,
                key=lambda x: float(x.get("risk_reward") or 0),
                reverse=True,
            ),
            "filter_counts": filter_counts,
            "price_source": "Nasdaq + OpenTerminal + Twelve Data Movers + PanWatch",
            "discovery_sources": discovery_diagnostics,
            "discovery_source_errors": discovery_source_errors,
            "momentum_source": "Multi-source US movers + OHLCV staging",
        "momentum_rules": {
            "small": {"price": "0.30-6.00", "change_pct": ">10", "volume": ">500000"},
            "large": {"market_cap": ">1B", "change_pct": ">3"},
            "rvol_formula": "today_volume / average_volume_last_10_sessions",
            "rvol_time_thresholds": MOMENTUM_RVOL_THRESHOLDS,
            "exchanges": sorted(ALLOWED_EXCHANGES),
            "earnings_warning_window_days": 5,
        },
            "twelve_data_quota_exhausted": _twelve_data_quota_exhausted,
        },
    }