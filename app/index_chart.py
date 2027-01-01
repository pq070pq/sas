"""Price history behind the interactive chart of the market indicators."""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import time
from datetime import date, datetime, timedelta, timezone

import httpx

from .config import settings
from .market import _xaus_json

logger = logging.getLogger(__name__)

RANGES = {"week": 7, "month": 31, "quarter": 92, "year": 366}
SYMBOLS = ("SPX", "IXIC", "DJI", "VIX", "XAU/USD", "BTC/USD")
_XAUS_CHARTS = {"SPX": "sp500", "IXIC": "nasdaq", "BTC/USD": "bitcoin"}
_FMP_INDICES = {"DJI": "^DJI", "VIX": "^VIX"}
_daily_cache: dict[str, tuple[float, str, list]] = {}
_daily_locks: dict[str, asyncio.Lock] = {}


def _stamp(day: str) -> int:
    return int(datetime.combine(date.fromisoformat(day[:10]), datetime.min.time(), timezone.utc).timestamp())


def _clean(pairs) -> list[list]:
    """Sorted, unique, positive values only; a gap stays a gap."""
    points = {}
    for stamp, value in pairs:
        try:
            stamp, value = int(stamp), float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if stamp > 0 and 0 < value < float("inf"):
            points[stamp] = value
    return [[stamp, round(points[stamp], 4)] for stamp in sorted(points)]


def _rows(rows, day_key: str, *value_keys: str) -> list[list]:
    pairs = []
    for row in rows if isinstance(rows, list) else []:
        try:
            pairs.append((_stamp(str(row[day_key])), next(row[k] for k in value_keys if row.get(k) is not None)))
        except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
            continue
    return _clean(pairs)


async def _fmp_daily(symbol: str) -> list[list]:
    from .key_pool import parse_keys

    keys = parse_keys(getattr(settings, "fmp_api_keys", ""), getattr(settings, "fmp_api_key", ""))
    today = datetime.now(timezone.utc).date()
    async with httpx.AsyncClient(timeout=8) as client:
        for key in keys:
            response = await client.get(
                "https://financialmodelingprep.com/stable/historical-price-eod/light",
                params={"symbol": _FMP_INDICES[symbol], "from": (today - timedelta(days=370)).isoformat(),
                        "to": today.isoformat(), "apikey": key},
            )
            if response.status_code in (401, 402, 403, 429):
                continue
            response.raise_for_status()
            return _rows(response.json(), "date", "price", "close")
    return []


async def _fred_vix(_symbol: str) -> list[list]:
    since = datetime.now(timezone.utc).date() - timedelta(days=370)
    async with httpx.AsyncClient(timeout=8, follow_redirects=True) as client:
        response = await client.get(
            "https://fred.stlouisfed.org/graph/fredgraph.csv",
            params={"id": "VIXCLS", "cosd": since.isoformat()}, headers={"User-Agent": "SAS-PRO/2.1"},
        )
        response.raise_for_status()
    return _rows(list(csv.DictReader(io.StringIO(response.text))), "observation_date", "VIXCLS")


async def _year_of_closes(symbol: str) -> tuple[str, list]:
    """One yearly series per index serves every range, so providers are asked at most hourly."""
    async with _daily_locks.setdefault(symbol, asyncio.Lock()):
        kept = _daily_cache.get(symbol)
        if kept and time.monotonic() - kept[0] < (3600 if kept[2] else 300):
            return kept[1], kept[2]
        sources = [("FMP", _fmp_daily)] + ([("FRED • Cboe", _fred_vix)] if symbol == "VIX" else [])
        for name, source in sources:
            try:
                points = await source(symbol)
            except Exception as exc:
                logger.info("INDEX_CHART_SOURCE_FAILED symbol=%s source=%s error=%s", symbol, name, type(exc).__name__)
                continue
            if len(points) > 1:
                _daily_cache[symbol] = (time.monotonic(), name, points)
                return name, points
        name, points = (kept[1], kept[2]) if kept else ("", [])
        _daily_cache[symbol] = (time.monotonic() - 3300 if points else time.monotonic(), name, points)
        return name, points


async def index_history(symbol: str, span: str) -> dict:
    """Closes for one range. Empty when no source has them; nothing is filled in."""
    intraday, source, points = False, "XAUS", []
    if symbol in _XAUS_CHARTS:
        intraday = span == "week"
        params = {"symbol": _XAUS_CHARTS[symbol], **(
            {"range": "5d", "interval": "30m"} if intraday
            else {"range": {"month": "1mo", "quarter": "3mo", "year": "1y"}[span], "interval": "1d"})}
        payload = await _xaus_json("chart", params, ttl=300 if intraday else 900)
        rows = (payload or {}).get("points") or []
        points = _clean((p.get("t"), p.get("c")) for p in rows if isinstance(p, dict))
    else:
        if symbol == "XAU/USD":
            # The spot archive, not the futures chart, so it agrees with the gold card.
            payload = await _xaus_json("history", {"days": 370, "compact": 1}, ttl=1800)
            points = _rows((payload or {}).get("points"), "d", "c")
        else:
            source, points = await _year_of_closes(symbol)
        if points:
            first = points[-1][0] - RANGES[span] * 86400
            points = [point for point in points if point[0] >= first]
    return {"symbol": symbol, "range": span, "intraday": intraday,
            "source": source if points else None, "points": points}
