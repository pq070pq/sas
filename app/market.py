import asyncio
import csv
import io
import logging
import time
import httpx
from .config import settings
from .twelve_guard import call as twelve_call

logger = logging.getLogger(__name__)

FINNHUB_SYMBOLS = {
    "SPX": "^GSPC",
    "IXIC": "^IXIC",
    "DJI": "^DJI",
    "BTC/USD": "BINANCE:BTCUSDT",
    "XAU/USD": "OANDA:XAU_USD",
    "VIX": "CBOE:VIX",
}

FMP_SYMBOLS = {
    "SPX": ["^GSPC"],
    "IXIC": ["^IXIC"],
    "DJI": ["^DJI"],
    # Do not use GLD as a gold spot proxy: its ETF share price is not USD/oz.
    "XAU/USD": ["GCUSD"],
    "VIX": ["^VIX"],
}

async def _finnhub_quote(symbol: str):
    """Finnhub quote with independent-key rotation and provider failover."""
    keys = [
        x.strip()
        for x in str(getattr(settings, "finnhub_api_keys", "") or "").replace("\n", ",").replace(";", ",").split(",")
        if x.strip()
    ]
    if getattr(settings, "finnhub_api_key", ""):
        keys.insert(0, settings.finnhub_api_key.strip())
    if not keys:
        return None
    mapped = FINNHUB_SYMBOLS.get(symbol, symbol)
    # Use the shared pool so a bad/rate-limited key is cooled down and the next
    # independently provisioned key is tried automatically.
    from .key_pool import KeyPool
    pool = getattr(_finnhub_quote, "_pool", None)
    if pool is None:
        pool = KeyPool(dict.fromkeys(keys), settings.api_key_cooldown_seconds)
        setattr(_finnhub_quote, "_pool", pool)
    async with httpx.AsyncClient(timeout=8) as client:
        for _ in range(max(1, pool.size)):
            key = await pool.acquire()
            if not key:
                break
            try:
                response = await client.get(
                    "https://finnhub.io/api/v1/quote",
                    params={"symbol": mapped, "token": key},
                )
                if response.status_code in (401, 403, 429):
                    logger.info("FINNHUB_QUOTE_FAILED symbol=%s status=%s", symbol, response.status_code)
                    retry = response.headers.get("Retry-After")
                    await pool.mark_failure(key, retry_after=int(retry) if retry and retry.isdigit() else None)
                    continue
                response.raise_for_status()
                data = response.json()
                price = data.get("c")
                if not _valid_price(price):
                    # The key worked; Finnhub simply has no price for this symbol. Blocking the key
                    # here would take Finnhub away from every other stock.
                    await pool.mark_success(key)
                    logger.info("FINNHUB_QUOTE_EMPTY symbol=%s", symbol)
                    return None
                await pool.mark_success(key)
                return {
                    "symbol": symbol,
                    "price": float(price),
                    "change_pct": data.get("dp"),
                    "source": "Finnhub",
                    "is_extended_hours": False,
                    "datetime": data.get("t"),
                }
            except Exception as exc:
                logger.info("FINNHUB_QUOTE_FAILED symbol=%s error=%s", symbol, type(exc).__name__)
                await pool.mark_failure(key)
    return None


async def _fmp_index_quote(symbol: str):
    """Fetch benchmark quotes through FMP's dedicated index endpoints.

    Stable stock quote endpoints may return an empty list for index symbols.
    Try the documented batch-index feed first, then legacy index quotes, and
    finally the stable single-symbol quote endpoint. Never substitute an ETF.
    """
    keys = [x.strip() for x in str(getattr(settings, "fmp_api_keys", "") or "").split(",") if x.strip()]
    if getattr(settings, "fmp_api_key", ""):
        keys.insert(0, settings.fmp_api_key.strip())
    keys = list(dict.fromkeys(keys))
    mapped = {"SPX": "^GSPC", "IXIC": "^IXIC", "DJI": "^DJI"}.get(symbol)
    if not keys or not mapped:
        return None

    def matching_row(data):
        rows = data if isinstance(data, list) else (
            data.get("data", []) if isinstance(data, dict) else []
        )
        aliases = {
            "SPX": {"^GSPC", "GSPC", "SP500", "S&P 500", "S&P500"},
            "IXIC": {"^IXIC", "IXIC", "NASDAQCOM", "NASDAQ COMPOSITE"},
            "DJI": {"^DJI", "DJI", "DJIA", "DOW JONES", "DOW JONES INDUSTRIAL AVERAGE"},
        }[symbol]
        for candidate in rows:
            if not isinstance(candidate, dict):
                continue
            candidate_symbol = str(candidate.get("symbol") or candidate.get("name") or "").strip().upper()
            if candidate_symbol not in aliases and str(candidate.get("symbol") or "").strip().upper() != mapped:
                continue
            price = candidate.get("price")
            if not _valid_price(price):
                price = candidate.get("indexValue")
            if not _valid_price(price):
                price = candidate.get("value")
            if _valid_price(price):
                return {
                    "symbol": symbol,
                    "price": float(price),
                    "change_pct": candidate.get("changePercentage", candidate.get("changesPercentage")),
                    "source": "FMP Index",
                    "is_extended_hours": False,
                    "datetime": candidate.get("timestamp") or candidate.get("date"),
                }
        return None

    async with httpx.AsyncClient(timeout=5, follow_redirects=True) as client:
        for key in keys:
            requests = [
                ("https://financialmodelingprep.com/stable/batch-index-quotes", {"apikey": key}),
                ("https://financialmodelingprep.com/api/v3/quotes/index", {"apikey": key}),
                ("https://financialmodelingprep.com/stable/quote", {"symbol": mapped, "apikey": key}),
            ]
            for url, params in requests:
                try:
                    response = await client.get(url, params=params)
                    if response.status_code >= 400:
                        continue
                    result = matching_row(response.json())
                    if result:
                        return result
                except Exception as exc:
                    logger.info("FMP_INDEX_SOURCE_FAILED symbol=%s endpoint=%s error=%s", symbol, url.rsplit("/", 1)[-1], type(exc).__name__)
    return None


async def _fmp_quote(symbol: str):
    """FMP quote with per-key cooldown and automatic failover."""
    from .key_pool import KeyPool, parse_keys
    keys = parse_keys(getattr(settings, "fmp_api_keys", ""), getattr(settings, "fmp_api_key", ""))
    if not keys:
        return None
    pool = getattr(_fmp_quote, "_pool", None)
    if pool is None or getattr(_fmp_quote, "_pool_keys", None) != tuple(keys):
        pool = KeyPool(keys, settings.api_key_cooldown_seconds)
        setattr(_fmp_quote, "_pool", pool)
        setattr(_fmp_quote, "_pool_keys", tuple(keys))

    mapped_symbols = FMP_SYMBOLS.get(symbol, [symbol])
    if isinstance(mapped_symbols, str):
        mapped_symbols = [mapped_symbols]
    async with httpx.AsyncClient(timeout=8) as c:
        for _ in range(max(1, pool.size)):
            key = await pool.acquire()
            if not key:
                break
            key_failed = False
            failure_marked = False
            for mapped in mapped_symbols:
                try:
                    r = await c.get(
                        "https://financialmodelingprep.com/stable/quote",
                        params={"symbol": mapped, "apikey": key},
                    )
                    if r.status_code in (401, 403, 429):
                        retry = r.headers.get("Retry-After")
                        await pool.mark_failure(key, retry_after=int(retry) if retry and retry.isdigit() else None)
                        failure_marked = True
                        key_failed = True
                        break
                    if r.status_code >= 500:
                        key_failed = True
                        break
                    if r.status_code in (400, 402, 404):
                        # Symbol outside this plan or unknown: the credential itself is fine.
                        logger.info("FMP_QUOTE_NOT_COVERED symbol=%s status=%s", mapped, r.status_code)
                        continue
                    r.raise_for_status()
                    data = r.json()
                    row = data[0] if isinstance(data, list) and data else None
                    if not isinstance(row, dict):
                        continue
                    price = row.get("price")
                    if not _valid_price(price):
                        continue
                    change_pct = row.get("changePercentage")
                    if change_pct is None and _valid_price(row.get("previousClose")):
                        prev = float(row["previousClose"])
                        change_pct = ((float(price) - prev) / prev) * 100 if prev else None
                    await pool.mark_success(key)
                    return {
                        "symbol": symbol,
                        "price": float(price),
                        "change_pct": change_pct,
                        "source": "FMP" if mapped == mapped_symbols[0] else f"FMP Proxy ({mapped})",
                        "is_extended_hours": False,
                        "datetime": row.get("timestamp"),
                    }
                except Exception as exc:
                    logger.info("FMP_QUOTE_FAILED symbol=%s error=%s", symbol, type(exc).__name__)
                    key_failed = True
                    break
            if key_failed:
                # Cool down only this credential; preserve Retry-After when supplied.
                if not failure_marked:
                    await pool.mark_failure(key)
                continue
            # The key answered but has no price for this symbol; other keys would say the same.
            return None
    return None


_FRED_INDEX_MAP = {
    "SPX": "SP500",
    "IXIC": "NASDAQCOM",
    "DJI": "DJIA",
    "VIX": "VIXCLS",
}
_FRED_CACHE = {}

_US_INDICES = {"SPX", "IXIC", "DJI", "VIX"}
_XAUS_INDEX_MAP = {"SPX": "sp500", "IXIC": "nasdaq"}
_XAUS_CACHE = {}
_AR_WEEKDAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
_AR_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")


def _index_quote_date(value):
    """New York trading date of a provider timestamp, or None when it is unknown."""
    from datetime import date, datetime, timezone
    from zoneinfo import ZoneInfo

    if value in (None, ""):
        return None
    market_tz = ZoneInfo("America/New_York")
    text = str(value).strip()
    try:
        number = float(text)
    except ValueError:
        number = None
    try:
        if number is not None:
            if number <= 0:
                return None
            if number > 1e11:
                number /= 1000
            return datetime.fromtimestamp(number, timezone.utc).astimezone(market_tz).date()
        if len(text) == 10:
            return date.fromisoformat(text)
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return (stamp.astimezone(market_tz) if stamp.tzinfo else stamp).date()
    except (ValueError, OverflowError, OSError):
        return None


def _last_completed_session(now=None):
    """Date of the latest US session that has already closed."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from .market_calendar import early_close_time, us_market_holidays

    market_tz = ZoneInfo("America/New_York")
    now = (now or datetime.now(market_tz)).astimezone(market_tz)
    day = now.date()
    if (now.hour, now.minute) < tuple(early_close_time(day)):
        day -= timedelta(days=1)
    while day.weekday() >= 5 or day in us_market_holidays(day.year):
        day -= timedelta(days=1)
    return day


def _index_is_current(item, now=None) -> bool:
    observed = _index_quote_date((item or {}).get("datetime"))
    return observed is not None and observed >= _last_completed_session(now)


def _index_date_note(item, now=None):
    """Arabic line that says which session an index value belongs to."""
    observed = _index_quote_date((item or {}).get("datetime"))
    if observed is None:
        return None
    completed = _last_completed_session(now)
    if observed > completed and observed.weekday() >= 5:
        observed = completed  # A weekend timestamp still carries the last session's value.
    if observed > completed:
        return "جلسة اليوم • قد يتأخر السعر"
    note = f"إغلاق {_AR_WEEKDAYS[observed.weekday()]} {observed.day} {_AR_MONTHS[observed.month - 1]}"
    return note if observed == completed else note + " • لم يصل إغلاق أحدث"


async def _xaus_json(path: str, params: dict, ttl: float):
    """Keyless XAUS API (commercial use allowed); cached to stay far below its limits."""
    key = (path, tuple(sorted(params.items())))
    now = asyncio.get_running_loop().time()
    cached = _XAUS_CACHE.get(key)
    if cached and now - cached[0] < ttl:
        return cached[1]
    payload = None
    try:
        async with httpx.AsyncClient(timeout=6, follow_redirects=True) as client:
            r = await client.get(f"https://xaus.com/api/v1/{path}", params=params, headers={"User-Agent": "SAS-PRO/2.1"})
            r.raise_for_status()
            payload = r.json()
    except Exception as exc:
        logger.info("XAUS_FAILED path=%s error=%s", path, type(exc).__name__)
    if not isinstance(payload, dict):
        # Keep a failure for a minute only, so a busy page does not repeat it on every request.
        # The last good reply stays usable: every value in it carries its own date.
        payload = cached[1] if cached else None
        _XAUS_CACHE[key] = (now - ttl + 60, payload)
        return payload
    _XAUS_CACHE[key] = (now, payload)
    return payload


async def _xaus_index_quote(symbol: str):
    """Daily S&P 500 / Nasdaq Composite bars with their dates; change is against the prior bar."""
    mapped = _XAUS_INDEX_MAP.get(symbol)
    if not mapped:
        return None
    payload = await _xaus_json("chart", {"symbol": mapped, "range": "1mo", "interval": "1d"}, ttl=300)
    bars = {}
    for point in (payload or {}).get("points") or []:
        day = _index_quote_date(point.get("t")) if isinstance(point, dict) else None
        if day and _valid_price(point.get("c")):
            bars[day] = float(point["c"])
    if not bars:
        return None
    days = sorted(bars)
    price = bars[days[-1]]
    previous = bars[days[-2]] if len(days) > 1 else None
    return {
        "symbol": symbol,
        "price": price,
        "change_pct": ((price - previous) / previous) * 100 if previous else None,
        "previous_close": previous,
        "source": "XAUS",
        "stale": days[-1] <= _last_completed_session(),
        "is_extended_hours": False,
        "datetime": days[-1].isoformat(),
    }


async def _xaus_gold_change(price, as_of):
    """Gold's change against the last finished trading day, or None when that close is not final."""
    from datetime import datetime, timedelta, timezone

    try:
        day = datetime.fromisoformat(str(as_of).replace("Z", "+00:00")).astimezone(timezone.utc).date()
    except ValueError:
        return None
    # Spot is closed at the weekend: the price shown is still Friday's.
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    payload = await _xaus_json("history", {"days": 30, "compact": 1}, ttl=1800)
    if not payload:
        return None
    updated = str(payload.get("updated_at") or "")[:10]
    earlier = [
        (str(p.get("d"))[:10], p.get("c")) for p in payload.get("points") or []
        if isinstance(p, dict) and str(p.get("d"))[:10] < day.isoformat() and _valid_price(p.get("c"))
    ]
    if not earlier:
        return None
    close_day, close = max(earlier)
    if updated <= close_day:
        return None
    return (float(price) - float(close)) / float(close) * 100


async def _fred_index_quote(symbol: str):
    """Keyless daily-close fallback for US indices.

    Used only after the configured market-data providers fail. FRED carries
    daily closes for S&P 500, Nasdaq Composite and Dow Jones Industrial
    Average, so a weekend/holiday message can still show the last real close.
    """
    from datetime import date as date_cls, timedelta

    series = _FRED_INDEX_MAP.get(symbol)
    if not series:
        return None

    cached = _FRED_CACHE.get(series)
    if cached:
        cached_at, cached_item = cached
        if (asyncio.get_running_loop().time() - cached_at) < 900:
            return dict(cached_item)

    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=True) as client:
            r = await client.get(
                "https://fred.stlouisfed.org/graph/fredgraph.csv",
                params={"id": series, "cosd": (date_cls.today() - timedelta(days=30)).isoformat()},
                headers={"User-Agent": "SAS-PRO/2.1"},
            )
            r.raise_for_status()

        rows = list(csv.DictReader(io.StringIO(r.text)))
        values = []
        for row in rows:
            try:
                value = float(row.get(series, ""))
                if value > 0:
                    # FRED renamed this column; without it the close had no date.
                    values.append((row.get("observation_date") or row.get("DATE"), value))
            except (TypeError, ValueError):
                continue

        if not values:
            return None

        date, price = values[-1]
        previous = values[-2][1] if len(values) > 1 else None
        change_pct = ((price - previous) / previous) * 100 if previous else None
        item = {
            "symbol": symbol,
            "price": float(price),
            "change_pct": change_pct,
            "source": "FRED Last Close",
            "is_extended_hours": False,
            "datetime": date,
        }
        _FRED_CACHE[series] = (asyncio.get_running_loop().time(), dict(item))
        return item
    except Exception as exc:
        logger.warning("FRED_INDEX_FAILED symbol=%s series=%s error=%s", symbol, series, type(exc).__name__)
        return None


def _valid_price(value):
    try:
        return value is not None and float(value) > 0
    except Exception:
        return False


async def _twelve_last_close(symbol: str):
    """Return the latest two daily closes for macro assets when quote endpoints are empty."""
    if not settings.twelve_data_api_key:
        return None
    async with httpx.AsyncClient(timeout=12) as c:
        r = await twelve_call(
            c.get,
            "https://api.twelvedata.com/time_series",
            params={
                "symbol": symbol,
                "interval": "1day",
                "outputsize": 2,
                "apikey": settings.twelve_data_api_key,
            },
        )
        if r.status_code >= 400:
            return None
        data = r.json()
        values = data.get("values") or []
        if not values:
            return None

        latest = values[0]
        price = latest.get("close")
        if not _valid_price(price):
            return None

        change_pct = None
        if len(values) > 1 and _valid_price(values[1].get("close")):
            previous = float(values[1]["close"])
            change_pct = ((float(price) - previous) / previous) * 100 if previous else None

        return {
            "symbol": symbol,
            "price": float(price),
            "change_pct": change_pct,
            "source": "Twelve Data Last Close",
            "is_extended_hours": False,
            "datetime": latest.get("datetime"),
        }


async def _stooq_quote(symbol: str):
    """Keyless stock quote fallback with a verified daily change when possible.

    The snapshot endpoint does not include change percentage, so keep its price
    and read daily history before returning. Change is calculated only against
    an actual prior close from the same symbol.
    """
    mapped = {
        "SPX": "^spx",
        "IXIC": "^ndq",
        "DJI": "^dji",
        "VIX": "^vix",
        "XAU/USD": "xauusd",
        "BTC/USD": "btcusd",
    }.get(symbol, f"{str(symbol).lower()}.us")
    if not mapped:
        return None

    headers = {"User-Agent": "Mozilla/5.0 SAS-PRO/2.1"}
    snapshot = None
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=True) as client:
            # Latest snapshot. Do not return yet: it has no verified change%.
            try:
                r = await client.get(
                    "https://stooq.com/q/l/",
                    params={"s": mapped, "f": "sd2t2ohlcvn", "e": "csv"},
                    headers=headers,
                )
                if r.status_code < 400:
                    rows = list(csv.DictReader(io.StringIO(r.text)))
                    row = rows[0] if rows else None
                    if isinstance(row, dict) and _valid_price(row.get("Close")):
                        snapshot = {
                            "price": float(row["Close"]),
                            "date": str(row.get("Date", "")).strip(),
                            "time": str(row.get("Time", "")).strip(),
                        }
            except Exception as exc:
                logger.info("STOOQ_SNAPSHOT_FAILED symbol=%s error=%s", symbol, type(exc).__name__)

            # Daily history gives the previous close needed for a real change.
            try:
                r = await client.get(
                    "https://stooq.com/q/d/l/",
                    params={"s": mapped, "i": "d"},
                    headers=headers,
                )
                if r.status_code < 400:
                    rows = list(csv.DictReader(io.StringIO(r.text)))
                    valid = [
                        row for row in rows
                        if isinstance(row, dict) and _valid_price(row.get("Close"))
                    ]
                    if valid:
                        latest = valid[-1]
                        latest_date = str(latest.get("Date", "")).strip()
                        snapshot_date = snapshot.get("date", "") if snapshot else ""
                        if snapshot:
                            if snapshot_date and latest_date == snapshot_date:
                                previous = valid[-2] if len(valid) > 1 else None
                            elif snapshot_date and latest_date < snapshot_date:
                                previous = latest
                            elif snapshot_date:
                                before_snapshot = [
                                    row for row in valid
                                    if str(row.get("Date", "")).strip() < snapshot_date
                                ]
                                previous = before_snapshot[-1] if before_snapshot else None
                            else:
                                previous = valid[-2] if len(valid) > 1 else None
                            price = snapshot["price"]
                            timestamp = " ".join(
                                part for part in (snapshot_date, snapshot.get("time", "")) if part
                            )
                        else:
                            price = float(latest["Close"])
                            previous = valid[-2] if len(valid) > 1 else None
                            timestamp = latest_date

                        change_pct = None
                        previous_close = None
                        if previous and _valid_price(previous.get("Close")):
                            previous_close = float(previous["Close"])
                            if previous_close > 0:
                                change_pct = ((price - previous_close) / previous_close) * 100

                        return {
                            "symbol": symbol,
                            "price": price,
                            "change_pct": change_pct,
                            "previous_close": previous_close,
                            "source": (
                                "Stooq Snapshot" if snapshot else "Stooq Last Close"
                            ),
                            # Daily history is not an intraday/live quote. Keep this
                            # explicit so the UI can label it as the last close.
                            "stale": not bool(snapshot),
                            "is_extended_hours": False,
                            "datetime": timestamp,
                        }
            except Exception as exc:
                logger.info("STOOQ_DAILY_HISTORY_FAILED symbol=%s error=%s", symbol, type(exc).__name__)

            # Snapshot-only quote is valid, but its change must remain null.
            if snapshot:
                return {
                    "symbol": symbol,
                    "price": snapshot["price"],
                    "change_pct": None,
                    "source": "Stooq Snapshot",
                    "is_extended_hours": False,
                    "datetime": " ".join(
                        part for part in (snapshot["date"], snapshot["time"]) if part
                    ),
                }
    except Exception as exc:
        logger.warning("STOOQ_QUOTE_FAILED symbol=%s error=%s", symbol, type(exc).__name__)
    return None


async def _public_macro_quote(symbol: str):
    """Public no-key fallbacks for BTC and gold.

    Each provider is isolated so a network failure in one gold source does not
    prevent the next provider from being tried.
    """
    headers = {"User-Agent": "Mozilla/5.0 SAS-PRO/2.1"}

    if symbol == "BTC/USD":
        try:
            async with httpx.AsyncClient(
                timeout=6, follow_redirects=True, headers=headers
            ) as client:
                r = await client.get(
                    "https://data-api.binance.vision/api/v3/ticker/24hr",
                    params={"symbol": "BTCUSDT"},
                )
                if r.status_code < 400:
                    d = r.json()
                    if _valid_price(d.get("lastPrice")):
                        return {
                            "symbol": symbol,
                            "price": float(d["lastPrice"]),
                            "change_pct": d.get("priceChangePercent"),
                            "source": "Binance Public",
                            "is_extended_hours": False,
                            "datetime": d.get("closeTime"),
                        }
        except Exception as exc:
            logger.warning(
                "PUBLIC_MACRO_SOURCE_FAILED symbol=%s source=Binance error=%s",
                symbol,
                type(exc).__name__,
            )
        return None

    if symbol != "XAU/USD":
        return None

    # Gold source 1: XAUS public API (keyless, explicit freshness state).
    try:
        async with httpx.AsyncClient(
            timeout=5, follow_redirects=True, headers=headers
        ) as client:
            r = await client.get("https://xaus.com/api/v1/spot?currency=USD")
            if r.status_code < 400:
                d = r.json()
                price = d.get("spot_usd_oz")
                if not _valid_price(price):
                    xau = d.get("xau") or {}
                    price = xau.get("price")
                if _valid_price(price):
                    state = d.get("data_state") or {}
                    freshness = str(state.get("status") or "").strip().lower()
                    source = "XAUS Public"
                    if freshness == "stale":
                        source += " (stale last real price)"
                    elif freshness:
                        source += f" ({freshness})"
                    return {
                        "symbol": symbol,
                        "price": float(price),
                        "change_pct": await _xaus_gold_change(
                            price, d.get("price_as_of") or state.get("as_of") or d.get("updated_at")
                        ),
                        "source": source,
                        "is_extended_hours": False,
                        "datetime": d.get("updated_at") or state.get("as_of"),
                    }
    except Exception as exc:
        logger.warning(
            "PUBLIC_MACRO_SOURCE_FAILED symbol=%s source=XAUS error=%s",
            symbol,
            type(exc).__name__,
        )

    # Gold source 1: Metals.live.
    try:
        async with httpx.AsyncClient(
            timeout=5, follow_redirects=True, headers=headers
        ) as client:
            r = await client.get("https://api.metals.live/v1/spot")
            if r.status_code < 400:
                data = r.json()
                rows = data if isinstance(data, list) else []
                for row in rows:
                    if isinstance(row, dict) and _valid_price(row.get("gold")):
                        return {
                            "symbol": symbol,
                            "price": float(row["gold"]),
                            "change_pct": None,
                            "source": "Metals.live Public",
                            "is_extended_hours": False,
                            "datetime": (
                                rows[-1].get("timestamp")
                                if rows and isinstance(rows[-1], dict)
                                else None
                            ),
                        }
                    if (
                        isinstance(row, dict)
                        and str(row.get("metal", "")).lower() == "gold"
                        and _valid_price(row.get("price"))
                    ):
                        return {
                            "symbol": symbol,
                            "price": float(row["price"]),
                            "change_pct": None,
                            "source": "Metals.live Public",
                            "is_extended_hours": False,
                            "datetime": row.get("timestamp"),
                        }
    except Exception as exc:
        logger.warning(
            "PUBLIC_MACRO_SOURCE_FAILED symbol=%s source=Metals.live error=%s",
            symbol,
            type(exc).__name__,
        )

    # Gold source 2: GoldPrice.org.
    try:
        async with httpx.AsyncClient(
            timeout=5, follow_redirects=True, headers=headers
        ) as client:
            r = await client.get("https://data-asg.goldprice.org/dbXRates/USD")
            if r.status_code < 400:
                d = r.json()
                items = d.get("items") or []
                if items and _valid_price(items[0].get("xauPrice")):
                    item = items[0]
                    return {
                        "symbol": symbol,
                        "price": float(item["xauPrice"]),
                        "change_pct": item.get("pcXau"),
                        "source": "GoldPrice.org Public",
                        "is_extended_hours": False,
                        "datetime": d.get("ts"),
                    }
    except Exception as exc:
        logger.warning(
            "PUBLIC_MACRO_SOURCE_FAILED symbol=%s source=GoldPrice.org error=%s",
            symbol,
            type(exc).__name__,
        )

    return None

async def macro_quote(symbol: str):
    """Return market indicators with bounded provider timeouts and honest freshness labels."""
    diagnostics = []

    async def attempt(name, factory, timeout=5.0):
        try:
            result = await asyncio.wait_for(factory(), timeout=timeout)
            if result and _valid_price(result.get("price")):
                return result
            diagnostics.append(f"{name}:no_data")
        except Exception as exc:
            diagnostics.append(f"{name}:{type(exc).__name__}")
        return None

    # Keyless crypto/gold sources have been verified to return fresh data in production.
    if symbol in {"BTC/USD", "XAU/USD"}:
        result = await attempt("Public", lambda: _public_macro_quote(symbol), timeout=8.0)
        if result:
            return result

    # Configured providers first for the US indices, each bounded so a long API-key
    # rotation cannot starve the fallbacks. A value older than the last finished
    # session is kept only if no other source has a newer close.
    if symbol in _US_INDICES:
        found = []
        primary = [("FMPIndex", _fmp_index_quote)] if symbol != "VIX" else []
        for name, source in primary + [("FMP", _fmp_quote), ("Finnhub", _finnhub_quote)]:
            result = await attempt(name, lambda source=source: source(symbol), timeout=5.0)
            if result and _index_is_current(result):
                return result
            if result:
                found.append(result)
        closes = await asyncio.gather(
            attempt("XAUS", lambda: _xaus_index_quote(symbol), timeout=7.0),
            attempt("FRED", lambda: _fred_index_quote(symbol), timeout=7.0),
        )
        for result in closes:
            if result:
                result.setdefault("stale", True)
                found.append(result)
        if not any(_index_is_current(item) for item in found):
            result = await attempt("Stooq", lambda: _stooq_quote(symbol), timeout=8.0)
            if result:
                found.append(result)
        if found:
            # max() keeps the first of equals, so provider order still decides ties.
            return max(found, key=lambda item: str(_index_quote_date(item.get("datetime")) or ""))

    # General fallback path for any other macro symbols.
    result = await attempt("FMP", lambda: _fmp_quote(symbol), timeout=5.0)
    if result:
        return result
    result = await attempt("Finnhub", lambda: _finnhub_quote(symbol), timeout=5.0)
    if result:
        return result
    result = await attempt("Stooq", lambda: _stooq_quote(symbol), timeout=8.0)
    if result:
        return result

    try:
        item = await asyncio.wait_for(quote(symbol), timeout=5.0)
        if _valid_price(item.get("price")):
            return item
        diagnostics.append(f"Quote:{item.get('source', 'no_data')}")
    except Exception as exc:
        diagnostics.append(f"Quote:{type(exc).__name__}")

    try:
        last_close = await asyncio.wait_for(_twelve_last_close(symbol), timeout=5.0)
        if last_close:
            last_close["stale"] = True
            return last_close
        diagnostics.append("TwelveLastClose:no_data")
    except Exception as exc:
        diagnostics.append(f"TwelveLastClose:{type(exc).__name__}")

    logger.warning("MARKET_INDICATOR_PRICE_FAILED symbol=%s diagnostics=%s", symbol, " | ".join(diagnostics))
    return {
        "symbol": symbol,
        "price": None,
        "change_pct": None,
        "source": "unavailable",
        "diagnostic": " | ".join(diagnostics),
        "is_extended_hours": False,
    }

async def _panwatch_extended_quote(symbol: str, session: str | None, now=None) -> dict | None:
    """Fail closed: the bundled PanWatch /api/klines route returns daily bars.

    Its route delegates to KlineCollector.get_klines(), and the supported
    interval aggregation is daily/weekly/monthly. Passing "1min" does not
    create intraday bars; it returns the daily series unchanged. Do not
    reinterpret a daily candle's date as a live timestamp.
    """
    if session not in {"regular", "premarket", "afterhours", "night"}:
        return None

    logger.warning(
        "PANWATCH_INTRADAY_UNSUPPORTED symbol=%s session=%s "
        "reason=api_klines_uses_daily_kline_collector requested_interval=1min",
        symbol.upper(),
        session,
    )
    return None


def _quote_is_usable_for_session(quote_data: dict | None, session: str | None) -> bool:
    """Reject snapshots without a fresh provider timestamp before the radar gate.

    A valid price alone is not a live quote. Extended sessions additionally
    require the provider to identify the observation as extended-hours data.
    """
    if not isinstance(quote_data, dict) or not _valid_price(quote_data.get("price")):
        return False
    if session is None:
        return True
    from .radar_lifecycle import is_fresh_quote_timestamp

    extended = session in {"premarket", "afterhours", "night"}
    if not is_fresh_quote_timestamp(
        quote_data.get("datetime"),
        max_age_seconds=900 if extended else 300,
    ):
        return False
    if extended and not bool(quote_data.get("is_extended_hours")):
        return False
    if session == "night" and not bool(quote_data.get("is_overnight_hours")):
        return False
    return True


async def _yahoo_session_quote(symbol: str, session: str | None, now=None) -> dict | None:
    """Timestamped 1-minute Yahoo chart fallback for active US equity sessions only.

    This path is deliberately unavailable on holidays, weekends, and overnight ATS.
    It never promotes a daily close or a regular-session bar into an extended quote.
    """
    if session not in {"regular", "premarket", "afterhours"}:
        return None

    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from .market_calendar import early_close_time, us_market_holidays

    market_tz = ZoneInfo("America/New_York")
    now = now or datetime.now(market_tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=market_tz)
    now = now.astimezone(market_tz)
    if now.date() in us_market_holidays(now.year):
        return None

    regular_end_hour, regular_end_minute = early_close_time(now.date())
    if session == "premarket":
        start = now.replace(hour=4, minute=0, second=0, microsecond=0)
        end = now.replace(hour=9, minute=30, second=0, microsecond=0)
    elif session == "regular":
        start = now.replace(hour=9, minute=30, second=0, microsecond=0)
        end = now.replace(hour=regular_end_hour, minute=regular_end_minute, second=0, microsecond=0)
    else:
        start = now.replace(hour=regular_end_hour, minute=regular_end_minute, second=0, microsecond=0)
        end = now.replace(hour=20, minute=0, second=0, microsecond=0)
    if not start <= now < end:
        return None

    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=True) as client:
            response = await client.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol.upper()}",
                params={"range": "1d", "interval": "1m", "includePrePost": "true"},
                headers={
                    "User-Agent": "Mozilla/5.0 SAS-PRO/2.1",
                    "Accept": "application/json",
                },
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:
        logger.info("YAHOO_SESSION_QUOTE_FAILED symbol=%s error=%s", symbol, type(exc).__name__)
        return None

    chart = payload.get("chart") if isinstance(payload, dict) else None
    result_rows = chart.get("result") if isinstance(chart, dict) else None
    result = result_rows[0] if isinstance(result_rows, list) and result_rows else None
    if not isinstance(result, dict) or (chart or {}).get("error"):
        return None

    timestamps = result.get("timestamp") or []
    quote_rows = ((result.get("indicators") or {}).get("quote") or [])
    quote_row = quote_rows[0] if quote_rows and isinstance(quote_rows[0], dict) else {}
    closes = quote_row.get("close") or []
    volumes = quote_row.get("volume") or []
    observed = []
    for index, raw_stamp in enumerate(timestamps):
        if index >= len(closes) or index >= len(volumes):
            continue
        price = closes[index]
        volume = volumes[index]
        if price is None or volume is None:
            continue
        try:
            price = float(price)
            volume = max(0.0, float(volume))
            stamp = datetime.fromtimestamp(float(raw_stamp), timezone.utc).astimezone(market_tz)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if price <= 0 or not (start <= stamp <= now):
            continue
        observed.append((stamp, price, volume))

    if not observed:
        logger.info(
            "YAHOO_SESSION_QUOTE_EMPTY symbol=%s session=%s timestamps=%d bars=%d",
            symbol, session, len(timestamps), len(closes),
        )
        return None
    stamp, price, latest_volume = observed[-1]
    max_age = 300 if session == "regular" else 900
    age = (now.astimezone(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    session_volume = sum(row[2] for row in observed)
    if age < -60 or age > max_age or session_volume <= 0:
        logger.info(
            "YAHOO_SESSION_QUOTE_REJECTED symbol=%s session=%s age_seconds=%.1f session_volume=%.0f bars=%d",
            symbol, session, age, session_volume, len(observed),
        )
        return None

    meta = result.get("meta") or {}
    try:
        previous_close = float(meta.get("chartPreviousClose") or meta.get("previousClose") or 0)
    except (TypeError, ValueError):
        previous_close = 0.0
    change_pct = ((price - previous_close) / previous_close * 100.0) if previous_close > 0 else None
    logger.info(
        "YAHOO_SESSION_QUOTE_OK symbol=%s session=%s price=%.6f age_seconds=%.1f session_volume=%.0f",
        symbol, session, price, age, session_volume,
    )
    return {
        "symbol": symbol.upper(),
        "price": price,
        "change_pct": change_pct,
        "source": "Yahoo Finance Session 1m",
        "is_extended_hours": session != "regular",
        "is_overnight_hours": False,
        "datetime": stamp.isoformat(),
        "session_volume": session_volume,
        "last_bar_volume": latest_volume,
    }


async def quote(symbol: str, prefer_extended: bool = False, session: str | None = None):
    """Return a real quote using rotating keys and independent provider fallbacks."""
    if prefer_extended and (settings.twelve_data_api_key or settings.twelve_data_api_keys):
        try:
            async with httpx.AsyncClient(timeout=12) as client:
                r = await twelve_call(
                    client.get,
                    "https://api.twelvedata.com/quote",
                    params={"symbol": symbol, "prepost": "true"},
                )
                r.raise_for_status()
                d = r.json()
                extended_price = d.get("extended_price")
                if _valid_price(extended_price):
                    extended_quote = {
                        "symbol": symbol,
                        "price": float(extended_price),
                        "change_pct": d.get("extended_percent_change", d.get("percent_change")),
                        "source": "Twelve Data Extended Hours",
                        "is_extended_hours": True,
                        "datetime": d.get("extended_datetime") or d.get("datetime") or d.get("timestamp"),
                    }
                    if _quote_is_usable_for_session(extended_quote, session):
                        return extended_quote
                    logger.info("EXTENDED_QUOTE_REJECTED symbol=%s reason=missing_or_stale_timestamp", symbol)
        except Exception as exc:
            logger.info("EXTENDED_QUOTE_FAILED symbol=%s error=%s", symbol, type(exc).__name__)

    # Prefer a timestamped PanWatch 1-minute bar from the actual current
    # session before slower quote snapshots. This gives the channel gate a real
    # provider observation time and session volume; it never stamps retrieval
    # time onto an older candle.
    if session in {"regular", "premarket", "afterhours", "night"}:
        panwatch_quote = await _panwatch_extended_quote(symbol, session)
        if panwatch_quote and _quote_is_usable_for_session(panwatch_quote, session):
            return panwatch_quote
        if panwatch_quote:
            logger.info("PANWATCH_QUOTE_REJECTED symbol=%s reason=missing_or_stale_timestamp", symbol)

    # Prefer FMP's direct equity quote before Finnhub because the current
    # session can advance while a provider's last quote remains behind.
    # Both are existing configured sources; this does not consume Twelve Data credits.
    fmp = await _fmp_quote(symbol)
    if fmp and _quote_is_usable_for_session(fmp, session):
        return fmp
    if fmp and session is not None:
        logger.info("FMP_QUOTE_REJECTED symbol=%s reason=missing_or_stale_or_wrong_session", symbol)

    # Finnhub: rotate all independently configured keys if FMP has no valid quote.
    fallback = await _finnhub_quote(symbol)
    if fallback and _quote_is_usable_for_session(fallback, session):
        return fallback
    if fallback and session is not None:
        logger.info("FINNHUB_QUOTE_REJECTED symbol=%s reason=missing_or_stale_or_wrong_session", symbol)

    # 3) Twelve Data: twelve_guard rotates its own key pool.
    if settings.twelve_data_api_key or settings.twelve_data_api_keys:
        try:
            async with httpx.AsyncClient(timeout=12) as client:
                r = await twelve_call(
                    client.get,
                    "https://api.twelvedata.com/quote",
                    params={"symbol": symbol, "prepost": "true"},
                )
                r.raise_for_status()
                d = r.json()

                # During the regular session, never promote an extended-hours
                # quote to the live price. Extended price is only valid when the
                # caller explicitly requested an extended-session quote.
                if prefer_extended and _valid_price(d.get("extended_price")):
                    price = d.get("extended_price")
                    source = "Twelve Data Extended Hours"
                    change_pct = d.get("extended_percent_change")
                else:
                    price = d.get("price")
                    source = "Twelve Data"
                    change_pct = d.get("percent_change")
                    if not _valid_price(price):
                        price = d.get("close")
                        source = "Twelve Data Last Quote"
                if change_pct is None:
                    change_pct = d.get("percent_change")

                if not _valid_price(price):
                    price_r = await twelve_call(
                        client.get,
                        "https://api.twelvedata.com/price",
                        params={"symbol": symbol, "prepost": "true"},
                    )
                    price_r.raise_for_status()
                    pd = price_r.json()
                    price = pd.get("price")
                    source = "Twelve Data Price"

                if _valid_price(price):
                    quote_result = {
                        "symbol": symbol,
                        "price": float(price),
                        "change_pct": change_pct,
                        "source": source,
                        "is_extended_hours": bool(prefer_extended and _valid_price(d.get("extended_price"))),
                        "datetime": d.get("extended_datetime") or d.get("datetime") or d.get("timestamp"),
                    }
                    if _quote_is_usable_for_session(quote_result, session):
                        return quote_result
                    if session is not None:
                        logger.info("TWELVE_QUOTE_REJECTED symbol=%s reason=missing_or_stale_or_wrong_session", symbol)
        except Exception as exc:
            logger.warning("TWELVE_QUOTE_FAILED symbol=%s error=%s", symbol, type(exc).__name__)

    # 4) Keyless Stooq fallback before the scraped CUSP page. Stooq can provide
    # a timestamped snapshot and a daily change derived from an actual prior close.
    # Yahoo is a last-resort, timestamped 1-minute feed for supported live
    # exchange sessions only. The helper explicitly refuses holidays/weekends
    # and overnight ATS, preserving the user's no-Yahoo-on-holidays rule.
    yahoo_quote = await _yahoo_session_quote(symbol, session)
    if yahoo_quote and _quote_is_usable_for_session(yahoo_quote, session):
        return yahoo_quote

    stooq = await _stooq_quote(symbol)
    if stooq and _quote_is_usable_for_session(stooq, session):
        return stooq

    # 5) CUSP is a last-resort published page value, not a guaranteed live quote.
    # The UI marks it as delayed; its change stays null unless the page publishes
    # a current price and previous close from which a real percentage can be derived.
    try:
        from .cuspwealth_provider import get_cusp_asset
        cusp = await get_cusp_asset(symbol)
        if isinstance(cusp, dict) and _valid_price(cusp.get("price")):
            cusp_quote = {
                "symbol": symbol,
                "price": float(cusp["price"]),
                "change_pct": cusp.get("change_pct"),
                "source": "CUSP Wealth",
                "is_delayed": True,
                "is_extended_hours": False,
                "market_status": cusp.get("market_status"),
                "datetime": cusp.get("data_timestamp"),
                "cusp_metrics": cusp.get("metrics", {}),
                "source_url": cusp.get("source_url"),
            }
            if _quote_is_usable_for_session(cusp_quote, session):
                return cusp_quote
    except Exception as exc:
        logger.info("CUSP_QUOTE_FAILED symbol=%s error=%s", symbol, type(exc).__name__)

    logger.warning(
        "QUOTE_UNAVAILABLE symbol=%s attempted_sources=PanWatch,FMP,Finnhub,TwelveData,Yahoo,Stooq,CUSP",
        symbol,
    )
    return {
        "symbol": symbol,
        "price": None,
        "change_pct": None,
        "source": "unavailable",
        "diagnostic": "no_provider_returned_a_valid_price",
    }


_TICKER_CACHE = {}
_TICKER_REFRESH_TASK = None
_TICKER_SYMBOLS = [
    ("BTC/USD", "BTC"),
    ("XAU/USD", "GOLD"),
    ("SPX", "S&P 500"),
    ("IXIC", "NASDAQ"),
    ("DJI", "DOW JONES"),
    ("VIX", "VIX"),
]


async def _refresh_ticker_cache():
    async def one(symbol, label):
        # Seed index cards quickly from a real last-close source while slower
        # live providers are queried. This prevents blank cards during cold start.
        if symbol in _US_INDICES and not _valid_price((_TICKER_CACHE.get(symbol) or {}).get("price")):
            try:
                seed = await asyncio.wait_for(_fred_index_quote(symbol), timeout=9.0)
                if seed and _valid_price(seed.get("price")):
                    seed["label"] = label
                    seed["stale"] = True
                    seed["source"] = str(seed.get("source") or "FRED Last Close") + " — آخر إغلاق موثق"
                    _TICKER_CACHE[symbol] = dict(seed)
            except Exception as exc:
                logger.info("MARKET_INDEX_SEED_FAILED symbol=%s error=%s", symbol, type(exc).__name__)

        try:
            item = await asyncio.wait_for(macro_quote(symbol), timeout=35)
            item["label"] = label
            if _valid_price(item.get("price")):
                item["price"] = float(item["price"])
                known = _TICKER_CACHE.get(symbol)
                if symbol in _US_INDICES and known:
                    # A source that lags must not replace a newer close already shown.
                    new_day, known_day = (_index_quote_date(x.get("datetime")) for x in (item, known))
                    if known_day and (new_day is None or new_day < known_day):
                        return dict(known)
                _TICKER_CACHE[symbol] = dict(item)
                return item
            cached = _TICKER_CACHE.get(symbol)
            if cached:
                stale = dict(cached)
                stale["label"] = label
                stale["source"] = f"{stale.get('source', 'مصدر سابق')} — آخر سعر حقيقي محفوظ"
                stale["stale"] = True
                return stale
            return {
                "symbol": symbol, "label": label, "price": None,
                "change_pct": None, "source": "unavailable",
                "diagnostic": "provider_returned_no_valid_price",
            }
        except Exception as exc:
            cached = _TICKER_CACHE.get(symbol)
            if cached:
                stale = dict(cached)
                stale["label"] = label
                stale["source"] = f"{stale.get('source', 'مصدر سابق')} — آخر سعر حقيقي محفوظ"
                stale["stale"] = True
                return stale
            logger.warning("MARKET_TICKER_FAILED symbol=%s error=%s", symbol, type(exc).__name__)
            return {
                "symbol": symbol, "label": label, "price": None,
                "change_pct": None, "source": "unavailable",
                "diagnostic": f"timeout_or_source_error:{type(exc).__name__}",
            }

    return await asyncio.gather(*(one(symbol, label) for symbol, label in _TICKER_SYMBOLS))


async def ticker():
    """Return cached macro quotes immediately while refreshing providers in background."""
    global _TICKER_REFRESH_TASK

    def snapshot():
        rows = []
        for symbol, label in _TICKER_SYMBOLS:
            item = _TICKER_CACHE.get(symbol)
            if item and _valid_price(item.get("price")):
                row = dict(item)
                row["label"] = label
                if symbol in _US_INDICES:
                    row["as_of_note"] = _index_date_note(row)
                rows.append(row)
            else:
                rows.append({
                    "symbol": symbol, "label": label, "price": None,
                    "change_pct": None, "source": "جارٍ تحديث المصدر",
                    "diagnostic": "quote_refresh_in_progress",
                })
        return rows

    cached_rows = snapshot()
    if _TICKER_REFRESH_TASK is None or _TICKER_REFRESH_TASK.done():
        _TICKER_REFRESH_TASK = asyncio.create_task(_refresh_ticker_cache())

    # Keep this endpoint comfortably below the browser's 15-second request timeout.
    # The full provider chain can take 35 seconds, so wait only briefly and return
    # verified keyless snapshots while that refresh continues in the background.
    if any(not _valid_price(row.get("price")) for row in cached_rows):
        try:
            await asyncio.wait_for(asyncio.shield(_TICKER_REFRESH_TASK), timeout=3.0)
        except asyncio.TimeoutError:
            pass
        except Exception as exc:
            logger.warning("MARKET_TICKER_REFRESH_FAILED error=%s", type(exc).__name__)
        cached_rows = snapshot()

    missing_indices = [
        (symbol, label) for symbol, label in _TICKER_SYMBOLS
        if symbol in _US_INDICES
        and not _valid_price((_TICKER_CACHE.get(symbol) or {}).get("price"))
    ]
    # Run both no-key providers concurrently. The previous sequential 3-second
    # caps cancelled Stooq/FRED before their own HTTP timeouts, leaving cards blank.
    # Only verified daily closes are returned from this path and are marked stale.
    if missing_indices:
        async def resolve_index(item):
            symbol, label = item
            try:
                results = await asyncio.wait_for(
                    asyncio.gather(
                        _stooq_quote(symbol),
                        _fred_index_quote(symbol),
                        return_exceptions=True,
                    ),
                    timeout=8.0,
                )
            except asyncio.TimeoutError:
                logger.info("MARKET_INDEX_FALLBACK_TIMEOUT symbol=%s", symbol)
                return item, None, None
            stooq, fred = results
            if isinstance(stooq, dict) and _valid_price(stooq.get("price")):
                return item, stooq, "Stooq"
            if isinstance(fred, dict) and _valid_price(fred.get("price")):
                return item, fred, "FRED"
            errors = [type(x).__name__ for x in results if isinstance(x, Exception)]
            if errors:
                logger.info("MARKET_INDEX_FALLBACK_FAILED symbol=%s errors=%s", symbol, ",".join(errors))
            return item, None, None

        resolved = await asyncio.gather(*(resolve_index(item) for item in missing_indices))
        for (symbol, label), item, provider_name in resolved:
            if isinstance(item, dict) and _valid_price(item.get("price")):
                saved = dict(item)
                saved["symbol"] = symbol
                saved["label"] = label
                saved["stale"] = True
                saved["source"] = str(saved.get("source") or provider_name) + " — آخر إغلاق موثق"
                _TICKER_CACHE[symbol] = saved
    cached_rows = snapshot()
    return cached_rows
