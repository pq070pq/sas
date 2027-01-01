import asyncio
import copy
import csv
import math
import io
import time
import httpx
from .config import settings
from .twelve_guard import call as twelve_call
from .gann_engine import analyze_gann


# Failed optional providers must not consume a full timeout for every symbol.
# Cooldowns are process-local and short-lived; a provider can recover naturally.
_OHLCV_PROVIDER_COOLDOWNS: dict[str, float] = {}
_OHLCV_PROVIDER_FAILURE_STREAKS: dict[str, int] = {}


def _ohlcv_provider_available(name: str) -> bool:
    until = _OHLCV_PROVIDER_COOLDOWNS.get(name, 0.0)
    if until > time.monotonic():
        return False
    _OHLCV_PROVIDER_COOLDOWNS.pop(name, None)
    return True


def _ohlcv_provider_failed(
    name: str, *, cooldown_seconds: float = 300.0, threshold: int = 3, immediate: bool = False
) -> None:
    failures = _OHLCV_PROVIDER_FAILURE_STREAKS.get(name, 0) + 1
    if immediate or failures >= max(1, threshold):
        _OHLCV_PROVIDER_COOLDOWNS[name] = time.monotonic() + max(30.0, cooldown_seconds)
        _OHLCV_PROVIDER_FAILURE_STREAKS[name] = 0
    else:
        _OHLCV_PROVIDER_FAILURE_STREAKS[name] = failures


def _ohlcv_provider_succeeded(name: str) -> None:
    _OHLCV_PROVIDER_FAILURE_STREAKS.pop(name, None)
    _OHLCV_PROVIDER_COOLDOWNS.pop(name, None)



async def _stooq_ohlcv(symbol: str, days: int = 90):
    """Keyless daily OHLCV fallback."""
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 SAS-PRO/2.1"}) as client:
            stooq_symbol = symbol.lower() + ".us"
            r = await client.get("https://stooq.com/q/d/l/", params={"s": stooq_symbol, "i": "d"})
            if r.status_code >= 400:
                raise httpx.HTTPStatusError(
                    f"Stooq returned HTTP {r.status_code}",
                    request=r.request,
                    response=r,
                )
            # Stooq CSV headers are capitalized (Date, Open, High, Low, Close, Volume),
            # while the analysis pipeline consumes lowercase keys. Normalize here so
            # valid fallback candles are not silently discarded by OHLCV parsing.
            rows = []
            for raw in csv.DictReader(io.StringIO(r.text)):
                row = {str(k or "").strip().lower(): str(v or "").strip() for k, v in raw.items()}
                if not all(row.get(key) for key in ("date", "open", "high", "low", "close")):
                    continue
                try:
                    for key in ("open", "high", "low", "close"):
                        row[key] = float(row[key])
                    row["volume"] = float(row.get("volume") or 0)
                except (TypeError, ValueError):
                    continue
                rows.append(row)
            return rows[-max(20, min(int(days), 365)):]
    except Exception:
        raise

async def analyze(symbol: str):
    base = settings.panwatch_base_url.rstrip("/")
    params = {
        "allow_unbound": "true",
        "bypass_market_hours": "true",
        "wait": "true",
        "force_refresh": "true",
        "symbol": symbol.upper(),
        "market": "US",
        "name": symbol.upper(),
    }
    async with httpx.AsyncClient(timeout=settings.panwatch_timeout_seconds) as client:
        r = await client.post(
            f"{base}/api/stocks/0/agents/tradingagents/trigger",
            params=params,
        )
        r.raise_for_status()
        return r.json()


def _normalize_ohlcv_rows(rows):
    """Normalize provider-specific OHLCV records to the shape consumed by the chart."""
    if not isinstance(rows, (list, tuple)):
        return []
    normalized = []
    for item in rows:
        try:
            if isinstance(item, dict):
                lower = {str(k).strip().lower(): v for k, v in item.items()}
                def pick(*keys):
                    for key in keys:
                        value = lower.get(key)
                        if value not in (None, ""):
                            return value
                    return None
                stamp = pick("datetime", "date", "time", "timestamp", "t")
                op, hi, lo, cl = pick("open", "o"), pick("high", "h"), pick("low", "l"), pick("close", "c")
                vol = pick("volume", "vol", "v")
            elif isinstance(item, (list, tuple)) and len(item) >= 5:
                # Common exchange kline layout: [time, open, high, low, close, volume].
                stamp, op, hi, lo, cl = item[:5]
                vol = item[5] if len(item) > 5 else 0
            else:
                continue
            op, hi, lo, cl = float(op), float(hi), float(lo), float(cl)
            if not all(math.isfinite(v) and v > 0 for v in (op, hi, lo, cl)):
                continue
            tolerance = max(abs(op), abs(hi), abs(lo), abs(cl), 1.0) * 1e-5
            if hi + tolerance < max(op, cl) or lo - tolerance > min(op, cl):
                continue
            normalized.append({
                "datetime": str(stamp or ""),
                "open": op, "high": max(hi, op, cl), "low": min(lo, op, cl),
                "close": cl, "volume": float(vol or 0),
            })
        except (TypeError, ValueError, OverflowError):
            continue
    normalized.sort(key=lambda row: row["datetime"])
    return normalized


def _normalize_yahoo_chart_payload(payload: dict) -> list[dict]:
    """Normalize Yahoo chart JSON to OHLCV rows without relying on pandas."""
    from datetime import datetime, timezone

    chart = payload.get("chart") if isinstance(payload, dict) else None
    results = chart.get("result") if isinstance(chart, dict) else None
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return []
    result = results[0]
    timestamps = result.get("timestamp") or []
    indicators = result.get("indicators") or {}
    quotes = indicators.get("quote") or []
    quote = quotes[0] if quotes and isinstance(quotes[0], dict) else {}
    opens, highs = quote.get("open") or [], quote.get("high") or []
    lows, closes = quote.get("low") or [], quote.get("close") or []
    volumes = quote.get("volume") or []
    rows = []
    for i, stamp in enumerate(timestamps):
        try:
            op, high, low, close = opens[i], highs[i], lows[i], closes[i]
            if None in (op, high, low, close):
                continue
            rows.append({
                "datetime": datetime.fromtimestamp(int(stamp), timezone.utc).strftime("%Y-%m-%d"),
                "open": float(op),
                "high": float(high),
                "low": float(low),
                "close": float(close),
                "volume": float(volumes[i] or 0) if i < len(volumes) else 0.0,
            })
        except (IndexError, TypeError, ValueError, OverflowError, OSError):
            continue
    return _normalize_ohlcv_rows(rows)


async def ohlcv(
    symbol: str,
    days: int = 90,
    interval: str = "1d",
    min_candles: int = 20,
    allow_twelve_data: bool = True,
    timeout_seconds: float | None = None,
    allow_yahoo: bool = False,
    skip_panwatch: bool = False,
):
    """Return observed OHLCV candles with explicit source diagnostics.

    Yahoo fallback is opt-in. The live radar enables it only while its session
    filter confirms an active US trading session; holiday scans keep it disabled.
    """
    # Keep the default 20-bar requirement for indicators/scanners, but allow chart-only callers to request a smaller real OHLC history.
    minimum = max(4, min(int(min_candles), 260))
    base = settings.panwatch_base_url.rstrip("/")
    request_timeout = settings.panwatch_timeout_seconds if timeout_seconds is None else httpx.Timeout(max(2.0, min(float(timeout_seconds), 15.0)), connect=min(3.0, max(1.5, float(timeout_seconds) / 2)))
    async with httpx.AsyncClient(timeout=request_timeout) as client:
        rows = []
        source = "unavailable"
        attempts = []
        if skip_panwatch:
            attempts.append("PanWatch:skipped_after_fast_attempt")
        else:
            try:
                r = await client.get(
                    f"{base}/api/klines/{symbol.upper()}",
                    params={"market": "US", "days": max(20, min(int(days), 365)), "interval": interval},
                )
                r.raise_for_status()
                payload = r.json()
                data = payload.get("data") or payload
                candidate_rows = data.get("klines", data.get("candles", data.get("values", []))) if isinstance(data, dict) else data
                candidate_rows = _normalize_ohlcv_rows(candidate_rows)
                if len(candidate_rows) >= minimum:
                    rows, source = candidate_rows, "PanWatch"
                elif candidate_rows:
                    rows, source = candidate_rows, "PanWatch (partial)"
                    attempts.append("PanWatch:insufficient")
            except Exception as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                attempts.append(f"PanWatch:HTTP{status_code}" if status_code else f"PanWatch:{type(exc).__name__}")
    
    
        if len(rows) < minimum and allow_yahoo:
            try:
                from datetime import datetime, timedelta, timezone
                end_ts = int(datetime.now(timezone.utc).timestamp())
                start_ts = int((datetime.now(timezone.utc) - timedelta(days=max(45, min(int(days), 365)))).timestamp())
                yahoo_interval = {"1d": "1d", "1h": "60m", "1wk": "1wk"}.get(interval, interval)
                r = await client.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol.upper()}",
                    params={
                        "period1": start_ts,
                        "period2": end_ts,
                        "interval": yahoo_interval,
                        "includePrePost": "false",
                        "events": "div,splits",
                    },
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                r.raise_for_status()
                candidate_rows = _normalize_yahoo_chart_payload(r.json())
                if len(candidate_rows) > len(rows):
                    rows = candidate_rows
                    source = "Yahoo Finance Candles" if len(candidate_rows) >= minimum else "Yahoo Finance Candles (partial)"
                if len(candidate_rows) < minimum:
                    attempts.append("Yahoo:insufficient")
            except Exception as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                attempts.append(f"Yahoo:HTTP{status_code}" if status_code else f"Yahoo:{type(exc).__name__}")
        if len(rows) < minimum and allow_twelve_data and (settings.twelve_data_api_key or settings.twelve_data_api_keys):
            try:
                r = await twelve_call(
                    client.get,
                    "https://api.twelvedata.com/time_series",
                    params={
                        "symbol": symbol.upper(),
                        # Twelve Data expects "1day", not the app's internal "1d".
                        "interval": {"1d": "1day", "1h": "1h", "1wk": "1week"}.get(interval, interval),
                        "outputsize": max(20, min(int(days), 365)),
                        "apikey": settings.twelve_data_api_key,
                    },
                )
                r.raise_for_status()
                candidate_rows = _normalize_ohlcv_rows(list(reversed((r.json()).get("values") or [])))
                if len(candidate_rows) > len(rows):
                    rows, source = candidate_rows, "Twelve Data (partial)" if len(candidate_rows) < minimum else "Twelve Data"
            except Exception as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                message = f"TwelveData:HTTP{status_code}" if status_code else f"TwelveData:{type(exc).__name__}"
                if isinstance(exc, RuntimeError) and "Twelve Data" in str(exc):
                    message = "TwelveData:" + str(exc)[:120]
                attempts.append(message)
            if len(rows) >= minimum: source = "Twelve Data"
            elif len(rows): attempts.append("TwelveData:insufficient")
        if len(rows) < minimum:
            # Finnhub can return 401/403 for every configured credential when
            # the plan or key pool is unauthorized. After repeated symbol-level
            # failures, cool it down instead of spending 3 requests per symbol.
            if not _ohlcv_provider_available("finnhub"):
                attempts.append("Finnhub:cooldown")
            else:
                finnhub_keys = [
                    item.strip()
                    for item in str(getattr(settings, "finnhub_api_keys", "") or "").replace("\\n", ",").replace(";", ",").split(",")
                    if item.strip()
                ]
                if getattr(settings, "finnhub_api_key", ""):
                    finnhub_keys.insert(0, str(settings.finnhub_api_key).strip())
                finnhub_keys = list(dict.fromkeys(key for key in finnhub_keys if key))
                auth_failures = 0
                for finnhub_key in finnhub_keys:
                    try:
                        from datetime import datetime, timedelta, timezone
                        end_ts = int(datetime.now(timezone.utc).timestamp())
                        start_ts = int((datetime.now(timezone.utc) - timedelta(days=max(45, min(int(days) * 2, 730)))).timestamp())
                        r = await client.get(
                            "https://finnhub.io/api/v1/stock/candle",
                            params={"symbol": symbol.upper(), "resolution": "D", "from": start_ts, "to": end_ts, "token": finnhub_key},
                        )
                        if r.status_code in (401, 403):
                            auth_failures += 1
                            attempts.append(f"Finnhub:HTTP{r.status_code}")
                            continue
                        if r.status_code == 429:
                            attempts.append("Finnhub:HTTP429 rate-limited; cooldown started")
                            _ohlcv_provider_failed("finnhub", cooldown_seconds=900, threshold=1, immediate=True)
                            break
                        r.raise_for_status()
                        _ohlcv_provider_succeeded("finnhub")
                        payload = r.json()
                        if payload.get("s") == "ok" and payload.get("c"):
                            candidate_rows = [{
                                "datetime": datetime.fromtimestamp(payload["t"][i], timezone.utc).strftime("%Y-%m-%d"),
                                "open": payload["o"][i], "high": payload["h"][i],
                                "low": payload["l"][i], "close": payload["c"][i],
                                "volume": payload["v"][i],
                            } for i in range(len(payload["c"]))]
                            if len(candidate_rows) > len(rows):
                                rows = candidate_rows
                                source = "Finnhub Candles" if len(candidate_rows) >= minimum else "Finnhub Candles (partial)"
                            if len(candidate_rows) < minimum:
                                attempts.append("Finnhub:insufficient")
                        else:
                            attempts.append(f"Finnhub:{payload.get('s', 'no_data')}")
                        break
                    except Exception as exc:
                        status_code = getattr(getattr(exc, "response", None), "status_code", None)
                        attempts.append(f"Finnhub:HTTP{status_code}" if status_code else f"Finnhub:{type(exc).__name__}")
                        if isinstance(exc, httpx.TimeoutException):
                            _ohlcv_provider_failed("finnhub", cooldown_seconds=300, threshold=2)
                        elif isinstance(exc, httpx.HTTPStatusError):
                            _ohlcv_provider_failed("finnhub", cooldown_seconds=300, threshold=2)
                        if status_code not in (401, 403):
                            break
                if finnhub_keys and auth_failures == len(finnhub_keys):
                    _ohlcv_provider_failed("finnhub", cooldown_seconds=900, threshold=3)
        if len(rows) < minimum:
            # Financial Modeling Prep is optional. Cool down after repeated
            # authorization failures so a bad key/plan does not delay every symbol.
            if not _ohlcv_provider_available("fmp"):
                attempts.append("FMP:cooldown")
            else:
                fmp_keys = [
                    item.strip()
                    for item in str(getattr(settings, "fmp_api_keys", "") or "").replace("\\n", ",").replace(";", ",").split(",")
                    if item.strip()
                ]
                if getattr(settings, "fmp_api_key", ""):
                    fmp_keys.insert(0, str(settings.fmp_api_key).strip())
                fmp_keys = list(dict.fromkeys(key for key in fmp_keys if key))
                auth_failures = 0
                for fmp_key in fmp_keys:
                    try:
                        from datetime import datetime, timedelta, timezone
                        end_date = datetime.now(timezone.utc).date()
                        start_date = end_date - timedelta(days=max(45, min(int(days) * 3, 1095)))
                        r = await client.get(
                            "https://financialmodelingprep.com/stable/historical-price-eod/full",
                            params={
                                "symbol": symbol.upper(),
                                "from": start_date.isoformat(),
                                "to": end_date.isoformat(),
                                "apikey": fmp_key,
                            },
                        )
                        if r.status_code in (401, 403):
                            auth_failures += 1
                            attempts.append(f"FMP:HTTP{r.status_code}")
                            continue
                        if r.status_code == 429:
                            attempts.append("FMP:HTTP429 rate-limited; cooldown started")
                            _ohlcv_provider_failed("fmp", cooldown_seconds=900, threshold=1, immediate=True)
                            break
                        r.raise_for_status()
                        _ohlcv_provider_succeeded("fmp")
                        payload = r.json()
                        fmp_rows = payload if isinstance(payload, list) else (payload.get("historical") or [])
                        normalized = []
                        for item in fmp_rows:
                            if not isinstance(item, dict):
                                continue
                            try:
                                normalized.append({
                                    "datetime": str(item.get("date") or item.get("datetime") or ""),
                                    "open": float(item["open"]),
                                    "high": float(item["high"]),
                                    "low": float(item["low"]),
                                    "close": float(item["close"]),
                                    "volume": float(item.get("volume") or 0),
                                })
                            except (KeyError, TypeError, ValueError):
                                continue
                        normalized.sort(key=lambda item: item["datetime"])
                        if len(normalized) > len(rows):
                            rows = normalized[-max(20, min(int(days), 365)):]
                            source = "Financial Modeling Prep" if len(normalized) >= minimum else "Financial Modeling Prep (partial)"
                        if len(normalized) >= minimum:
                            break
                        attempts.append("FMP:insufficient")
                    except Exception as exc:
                        status_code = getattr(getattr(exc, "response", None), "status_code", None)
                        attempts.append(f"FMP:HTTP{status_code}" if status_code else f"FMP:{type(exc).__name__}")
                        if isinstance(exc, httpx.TimeoutException):
                            _ohlcv_provider_failed("fmp", cooldown_seconds=300, threshold=2)
                        elif isinstance(exc, httpx.HTTPStatusError):
                            _ohlcv_provider_failed("fmp", cooldown_seconds=300, threshold=2)
                        if status_code not in (401, 403):
                            break
                if fmp_keys and auth_failures == len(fmp_keys):
                    _ohlcv_provider_failed("fmp", cooldown_seconds=900, threshold=3)
        if len(rows) < minimum:
            if not _ohlcv_provider_available("stooq"):
                attempts.append("Stooq:cooldown")
            else:
                try:
                    stooq_rows = await _stooq_ohlcv(symbol, days)
                    _ohlcv_provider_succeeded("stooq")
                    if len(stooq_rows) > len(rows):
                        rows = stooq_rows
                        source = "Stooq" if len(stooq_rows) >= minimum else "Stooq (partial)"
                    if len(stooq_rows) < minimum:
                        attempts.append("Stooq:insufficient")
                except Exception as exc:
                    # Preserve failure detail, but stop repeatedly waiting on a
                    # provider that is timing out for the entire symbol batch.
                    status_code = getattr(getattr(exc, "response", None), "status_code", None)
                    attempts.append(f"Stooq:HTTP{status_code}" if status_code else f"Stooq:{type(exc).__name__}")
                    if isinstance(exc, httpx.TimeoutException):
                        _ohlcv_provider_failed("stooq", cooldown_seconds=300, threshold=1, immediate=True)
                    else:
                        _ohlcv_provider_failed("stooq", cooldown_seconds=300, threshold=2)
    candles = []
    for row in rows:
        try:
            normalized = _normalize_ohlcv_rows([row])
            if normalized:
                candle = normalized[0]
                candles.append({**candle, "time": candle.get("datetime")})
        except (TypeError, ValueError, KeyError):
            continue
    return {"candles": candles, "source": source, "available": len(candles) >= minimum, "diagnostic": " | ".join(attempts) if attempts else None}


async def technical_targets(symbol: str):
    """Build targets from the same multi-provider OHLCV fallback used by the chart."""
    # Reuse the complete history pipeline (PanWatch -> Twelve Data -> Finnhub -> Stooq)
    # instead of querying only PanWatch/Stooq and leaving analysis empty when either fails.
    history = await ohlcv(symbol, days=90, interval="1d")
    rows = history.get("candles", []) if isinstance(history, dict) else []
    candles = []
    for row in rows:
        try:
            candles.append({
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row.get("volume") or 0),
                "date": row.get("date"),
            })
        except (TypeError, ValueError, KeyError):
            continue

    if len(candles) < 20:
        return {"status": "insufficient_data", "targets": [], "exit": None}

    last = candles[-1]
    price = last["close"]
    recent = candles[-20:-1]

    # Confirmed resistance/support: local swing levels with two candles on each side.
    resistances = []
    supports = []
    for i in range(2, len(candles) - 2):
        h = candles[i]["high"]
        l = candles[i]["low"]
        if h >= candles[i-1]["high"] and h >= candles[i-2]["high"] and h >= candles[i+1]["high"] and h >= candles[i+2]["high"]:
            if h > price * 1.003:
                resistances.append(h)
        if l <= candles[i-1]["low"] and l <= candles[i-2]["low"] and l <= candles[i+1]["low"] and l <= candles[i+2]["low"]:
            if l < price * 0.997:
                supports.append(l)

    def unique_levels(levels):
        out = []
        for level in sorted(levels):
            if not out or abs(level - out[-1]) / out[-1] > 0.01:
                out.append(level)
        return out

    resistances = unique_levels(resistances)
    supports = unique_levels(supports)

    # ATR(14) is used as a sanity check so targets are not placed unrealistically close.
    trs = []
    for i in range(1, len(candles)):
        cur, prev = candles[i], candles[i - 1]
        trs.append(max(cur["high"] - cur["low"], abs(cur["high"] - prev["close"]), abs(cur["low"] - prev["close"])))
    atr = sum(trs[-14:]) / min(14, len(trs[-14:]))
    min_distance = max(atr * 0.35, price * 0.01)

    targets = []
    for level in resistances:
        if level - price >= min_distance:
            targets.append(round(level, 4))
        if len(targets) == 5:
            break

    avg_volume = sum(c["volume"] for c in recent) / max(1, len(recent))
    current_volume = last["volume"]
    volume_ratio = current_volume / avg_volume if avg_volume else None

    # Keep only confirmed resistance levels. Do not fabricate targets or force a
    # minimum count; fewer than five real levels is valid and is reported as such.

    # Stop is shown only when a confirmed support exists. ATR is a diagnostic
    # measurement, never a fabricated target/stop for the Telegram report.
    below = [s for s in supports if s < price]
    exit_level = max(below) if below else None

    return {
        "status": "ok",
        "price": round(price, 4),
        "atr": round(atr, 4),
        "volume_ratio": round(volume_ratio, 2) if volume_ratio is not None else None,
        "resistances": targets,
        "support": round(exit_level, 4) if exit_level is not None else None,
        "targets": targets,
        # Every confirmed level, nearest first, for display. "resistances" above stays target-filtered.
        "support_levels": [round(x, 4) for x in sorted(below, reverse=True)[:4]],
        "resistance_levels": [round(x, 4) for x in resistances[:4]],
        "exit": round(exit_level, 4) if exit_level is not None else None,
        "method": "swing-resistance + ATR + volume confirmation",
    }


_TARGETS_TTL_SECONDS = 60.0
_targets_cache: dict[str, tuple[float, dict]] = {}
_targets_inflight: dict[str, asyncio.Task] = {}


async def shared_technical_targets(symbol: str) -> dict:
    """technical_targets() with one upstream fetch shared by near-simultaneous callers.

    The Mini App asks for levels and for the full analysis together; without this
    each request would spend its own OHLCV provider call. Only "ok" results are kept.
    """
    key = symbol.upper().strip()
    now = time.monotonic()
    hit = _targets_cache.get(key)
    if hit and now - hit[0] < _TARGETS_TTL_SECONDS:
        return copy.deepcopy(hit[1])
    task = _targets_inflight.get(key)
    if task is None or task.done():
        task = asyncio.create_task(technical_targets(key))
        _targets_inflight[key] = task

        def _finish(done: asyncio.Task) -> None:
            if _targets_inflight.get(key) is done:
                _targets_inflight.pop(key, None)
            if done.cancelled() or done.exception() is not None:
                return
            value = done.result()
            if isinstance(value, dict) and value.get("status") == "ok":
                if len(_targets_cache) >= 256:
                    _targets_cache.pop(min(_targets_cache, key=lambda k: _targets_cache[k][0]), None)
                _targets_cache[key] = (time.monotonic(), copy.deepcopy(value))

        task.add_done_callback(_finish)
    # A caller that goes away must not cancel the fetch the other one is waiting for.
    return copy.deepcopy(await asyncio.shield(task))


async def gann_analysis(symbol: str):
    """Analyze daily price/time cycles independently of radar selection gates."""
    history = await ohlcv(symbol, days=365, interval="1d")
    rows = history.get("candles", []) if isinstance(history, dict) else []
    return analyze_gann(rows)
