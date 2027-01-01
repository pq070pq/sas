"""Measure, and openly label, what the radar turned away without changing any radar decision.

The first rejection of each stock per market day is stored with its reasons. After the next
regular session closes, one-minute bars show what the price did afterwards. Nothing here feeds
back into the scanner or the channel gate. Channel notices state the reason and give no levels.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from .config import settings
from .db import RadarSignal, RejectedCandidate, ScheduledReport, SessionLocal
from .market_calendar import early_close_time, market_status, us_market_holidays

logger = logging.getLogger(__name__)

NY = ZoneInfo("America/New_York")
MOVER_MIN_PCT = 20.0
MOVER_MIN_VOLUME = 500_000
MAX_EXTRA_MOVERS = 25
UP_PCT, DOWN_PCT = 10.0, -7.0
ALERT_MIN_PCT = 50.0
ALERTS_PER_DAY = 5
LOOP_SECONDS = 1800
MAX_PER_LOOP = 120

# Subscriber wording and the owner's report use the same names.
REASONS = {
    "range": "سعره خارج نطاق الرادار (0.30–6 دولارات)",
    "not_reached": "لم يدخل قائمة الفحص في وقته",
    "adr": "صعد أكثر من مداه اليومي المعتاد",
    "no_setup": "لا توجد نقطة دخول واضحة",
    "volume": "حجم التداول غير كافٍ",
    "fake": "اختراق غير مؤكد",
    "bearish_pattern": "نموذج هابط على الرسم",
    "divergence": "الزخم يضعف رغم صعود السعر",
    "strategy": "لم تكتمل شروط الاستراتيجية",
    "live_price": "اجتاز الشروط ولم يتوفر سعر حي",
    "gate": "اجتاز الشروط ولم تقبله بوابة النشر",
    "other": "لم تكتمل شروط الرادار",
}
_BLOCKS = {
    "إنهاك ADR": "adr", "لا توجد بنية دخول واضحة": "no_setup", "حجم غير كافٍ": "volume",
    "اختراق وهمي": "fake", "رأس وكتفين هابط": "bearish_pattern", "انحراف RSI سلبي": "divergence",
}


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------- market days

def is_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in us_market_holidays(day.year)


def next_trading_day(day: date) -> date:
    day += timedelta(days=1)
    while not is_trading_day(day):
        day += timedelta(days=1)
    return day


def market_day(now: datetime) -> date:
    """The trading day a move belongs to: before 04:00 New York it is still the last session's."""
    local = now.astimezone(NY)
    day = local.date() if local.hour >= 4 else local.date() - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def _close(day: date) -> datetime:
    hour, minute = early_close_time(day)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY)


def watch_window(seen: datetime) -> tuple[datetime, datetime]:
    """From the rejection to that session's close, or the whole next session when it came later."""
    local = seen.astimezone(NY)
    day = local.date()
    if is_trading_day(day) and local.hour >= 4 and local < _close(day):
        return local, _close(day)
    if not (is_trading_day(day) and local.hour < 4):
        day = next_trading_day(day)
    return datetime(day.year, day.month, day.day, 9, 30, tzinfo=NY), _close(day)


def following_window(end: datetime) -> tuple[datetime, datetime]:
    day = next_trading_day(end.astimezone(NY).date())
    return datetime(day.year, day.month, day.day, 9, 30, tzinfo=NY), _close(day)


# ---------------------------------------------------------------- recording

def reason_codes(row: dict) -> list[str]:
    """Every rule that blocked an analysed stock, as the scanner recorded them."""
    codes = []
    for text in row.get("smart_levels_reasons") or []:
        text = str(text)
        if text.startswith("حظر: "):
            codes.append(_BLOCKS.get(text[5:], "other"))
    reason = str(row.get("reason") or "")
    if not codes and "سيولة/RVOL" in reason:
        codes.append("volume")
    if not codes and "لم تجتز استراتيجية" in reason:
        codes.append("strategy")
    if not codes and "سعر حي" in reason:
        codes.append("live_price")
    return list(dict.fromkeys(codes)) or ["other"]


def collect(diagnostics: dict, stocks: list[dict], movers: list[dict]) -> dict[str, dict]:
    """One entry per rejected stock: analysed and refused, passed but unpublished, or never analysed."""
    from .scanner import MAX_PRICE, MIN_PRICE, _is_excluded_security, _is_gap_watch_candidate

    found: dict[str, dict] = {}
    analysed = {str(x.get("symbol") or "").upper() for x in (diagnostics.get("error_examples") or [])}
    accepted = set()
    for row in stocks or []:
        symbol = str(row.get("symbol") or "").upper()
        gate = row.get("channel_gate") if isinstance(row.get("channel_gate"), dict) else {}
        analysed.add(symbol)
        if gate.get("passed") is False and "تحت المراقبة" not in str(gate.get("reason") or ""):
            code = "live_price" if "السعر" in str(gate.get("reason") or "") else "gate"
            found[symbol] = {**_facts(row), "codes": [code]}
        else:
            accepted.add(symbol)
    for row in diagnostics.get("filtered_examples") or []:
        symbol = str(row.get("symbol") or "").upper()
        analysed.add(symbol)
        found[symbol] = {**_facts(row), "codes": reason_codes(row)}

    extra = []
    for row in movers or []:
        symbol = str(row.get("symbol") or "").upper().strip()
        facts = _facts(row)
        if symbol in found:
            # The analysed record can lack a quote; the market list has it.
            found[symbol] = {**facts, **{k: v for k, v in found[symbol].items() if v is not None}}
            continue
        if (not symbol or symbol in analysed or symbol in accepted or _is_excluded_security(row)
                or (facts["change_pct"] or 0) < MOVER_MIN_PCT or (facts["volume"] or 0) < MOVER_MIN_VOLUME or not facts["price"]):
            continue
        in_range = MIN_PRICE <= facts["price"] <= MAX_PRICE or _is_gap_watch_candidate(row)
        extra.append((symbol, {**facts, "codes": ["not_reached" if in_range else "range"]}))
    extra.sort(key=lambda item: item[1]["change_pct"], reverse=True)
    for symbol, entry in extra[:MAX_EXTRA_MOVERS]:
        found[symbol] = entry
    found.pop("", None)
    return found


def _facts(row: dict) -> dict:
    change = row.get("change_pct")
    if change is None:
        change = row.get("changePercent")
    return {
        "price": _number(row.get("live_price")) or _number(row.get("price")),
        "change_pct": _number(change), "volume": _number(row.get("volume") or row.get("regularMarketVolume")),
        "rvol": _number(row.get("momentum_rvol_10d")) or _number(row.get("rvol")), "rsi": _number(row.get("rsi14")),
    }


async def _market_movers() -> list[dict]:
    from .scanner import _panwatch_discovery_rows
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                f"{settings.panwatch_base_url.rstrip('/')}/api/discovery/stocks",
                params={"market": "US", "mode": "gainers", "limit": 300},
            )
            response.raise_for_status()
            return _panwatch_discovery_rows(response.json())
    except Exception as exc:
        logger.info("REJECTIONS_MOVERS_UNAVAILABLE error=%s", type(exc).__name__)
        return []


def is_recordable(now: datetime) -> bool:
    """Regular and after-hours scans only.

    Before the open, and for the first minutes after it, the market list still carries the last
    session's moves, and overnight there is no live quote. Both would record things that did not happen.
    """
    session = market_status(now).get("session")
    local = now.astimezone(NY)
    return session == "afterhours" or (session == "regular" and (local.hour, local.minute) >= (9, 45))


async def record_cycle(diagnostics: dict, stocks: list[dict], now: datetime | None = None) -> int:
    """Store first rejections of this scan and keep the highest recorded move of known ones."""
    # SQLite keeps the clock but not the zone, so every stored time must be UTC.
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not is_recordable(now):
        return 0
    entries = collect(diagnostics or {}, stocks or [], await _market_movers())
    day = market_day(now).isoformat()
    added = 0
    async with SessionLocal() as db:
        known = {row.symbol: row for row in (await db.execute(
            select(RejectedCandidate).where(RejectedCandidate.session_date == day)
        )).scalars()}
        for symbol, entry in entries.items():
            row = known.get(symbol)
            change = entry["change_pct"]
            if row is None:
                db.add(RejectedCandidate(
                    symbol=symbol[:24], session_date=day, first_seen_at=now, price=entry["price"],
                    change_pct=change, max_change_pct=change, rvol=entry["rvol"], rsi=entry["rsi"],
                    reasons=json.dumps(entry["codes"]),
                ))
                added += 1
            elif change is not None and (row.max_change_pct is None or change > row.max_change_pct):
                row.max_change_pct = change
        await db.commit()
    return added


async def publish_alerts(now: datetime | None = None) -> int:
    """Tell the channel about the strongest refused risers: once per stock, a few a day, live price only."""
    from .reporting import rejected_mover_report
    from .speculative_radar import _finnhub_session_quote, speculative_report_key
    from .telegram import send_message

    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not settings.telegram_channel_id or not settings.telegram_bot_token:
        return 0
    if market_status(now).get("session") != "regular" or not is_recordable(now):
        return 0
    day = market_day(now).isoformat()
    async with SessionLocal() as db:
        rows = (await db.execute(select(RejectedCandidate).where(RejectedCandidate.session_date == day))).scalars().all()
        published = {symbol for (symbol,) in (await db.execute(select(RadarSignal.symbol).where(
            RadarSignal.session_date == day, RadarSignal.telegram_message_id.is_not(None),
        ))).all()}
        published |= {key for (key,) in (await db.execute(select(ScheduledReport.report_key).where(
            ScheduledReport.report_key.like(f"spec:{day}:%"),
        ))).all()}
    left = ALERTS_PER_DAY - sum(row.alerted_at is not None for row in rows)
    waiting = sorted((
        row for row in rows
        if row.alerted_at is None and (row.max_change_pct or 0) >= ALERT_MIN_PCT
        and row.symbol not in published and speculative_report_key(row.symbol, day) not in published
    ), key=lambda row: row.max_change_pct, reverse=True)
    sent = 0
    async with httpx.AsyncClient(timeout=8) as client:
        for row in waiting[:10]:
            if sent >= left:
                break
            quote = await _finnhub_session_quote(client, row.symbol)
            previous = (quote or {}).get("previous_close")
            if not quote or quote.get("quote_fresh") is not True or not previous:
                continue
            change = (quote["price"] / previous - 1) * 100
            if change < ALERT_MIN_PCT:
                continue
            async with SessionLocal() as db:
                stored = await db.get(RejectedCandidate, row.id)
                if stored is None or stored.alerted_at is not None:
                    continue
                # Reserve first: a lost confirmation must not repeat a public message.
                stored.alerted_at = now
                await db.commit()
            try:
                await send_message(settings.telegram_channel_id, rejected_mover_report(
                    row.symbol, price=quote["price"], change_pct=change, reason=REASONS[_codes(row)[0]], rvol=row.rvol,
                ))
                sent += 1
            except Exception as exc:
                logger.warning("REJECTED_ALERT_FAILED symbol=%s error=%s", row.symbol, type(exc).__name__)
    return sent


# ---------------------------------------------------------------- what happened next

def measure(bars: list[tuple], start: datetime, end: datetime, reference: float | None = None) -> dict | None:
    """Moves after ``start`` from (time, open, high, low, close) bars. None when coverage is incomplete."""
    inside = [bar for bar in bars if start <= bar[0] < end]
    gap = timedelta(minutes=30)
    if len(inside) < 5 or inside[0][0] - start > gap or end - inside[-1][0] > gap:
        return None
    reference = reference or inside[0][1]
    first = "none"
    for _, _, high, low, _ in inside:
        # When one bar holds both levels their order is unknown: count it against the stock.
        if (low / reference - 1) * 100 <= DOWN_PCT:
            first = "down"
            break
        if (high / reference - 1) * 100 >= UP_PCT:
            first = "up"
            break
    pct = lambda value: round((value / reference - 1) * 100, 2)
    return {
        "reference": reference, "high_pct": pct(max(bar[2] for bar in inside)),
        "low_pct": pct(min(bar[3] for bar in inside)), "end_pct": pct(inside[-1][4]), "first": first,
    }


async def _minute_bars(client, symbol: str) -> list[tuple]:
    from .panwatch import _normalize_ohlcv_rows
    from .speculative_radar import _parse_market_timestamp
    response = await client.get(
        f"{settings.panwatch_base_url.rstrip('/')}/api/klines/{symbol}",
        params={"market": "US", "days": 5, "interval": "1min"},
    )
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") or payload if isinstance(payload, dict) else payload
    if isinstance(data, dict):
        data = data.get("klines", data.get("candles", data.get("values", [])))
    bars = []
    for row in _normalize_ohlcv_rows(data):
        stamp = _parse_market_timestamp(row.get("datetime"))
        if stamp:
            bars.append((stamp, row["open"], row["high"], row["low"], row["close"]))
    return sorted(bars)


async def evaluate_due(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    settle = timedelta(minutes=20)
    async with SessionLocal() as db:
        rows = (await db.execute(
            select(RejectedCandidate).where(RejectedCandidate.state.in_(("waiting", "first_day")))
            .order_by(RejectedCandidate.first_seen_at)
        )).scalars().all()
    counts = {"checked": 0, "measured": 0, "unavailable": 0}
    async with httpx.AsyncClient(timeout=12) as client:
        for row in rows:
            seen = row.first_seen_at if row.first_seen_at.tzinfo else row.first_seen_at.replace(tzinfo=timezone.utc)
            start, end = watch_window(seen)
            if row.state == "first_day":
                start, end = following_window(end)
            if now < end + settle:
                continue
            if counts["checked"] >= MAX_PER_LOOP:
                break
            counts["checked"] += 1
            try:
                result = measure(await _minute_bars(client, row.symbol), start, end,
                                 row.ref_price if row.state == "first_day" else None)
            except Exception as exc:
                logger.info("REJECTIONS_BARS_UNAVAILABLE symbol=%s error=%s", row.symbol, type(exc).__name__)
                result = None
            if result and row.state == "waiting":
                row.ref_price, row.high_pct, row.low_pct = result["reference"], result["high_pct"], result["low_pct"]
                row.end_pct, row.first_move, row.state = result["end_pct"], result["first"], "first_day"
                counts["measured"] += 1
            elif result:
                row.next_high_pct, row.next_low_pct, row.next_end_pct = result["high_pct"], result["low_pct"], result["end_pct"]
                row.state = "done"
            elif now > end + timedelta(days=2):
                # The bars no longer reach back to that day.
                row.state = "done" if row.state == "first_day" else "unavailable"
                counts["unavailable"] += 1
            else:
                continue
            async with SessionLocal() as db:
                await db.merge(row)
                await db.commit()
            await asyncio.sleep(0.2)
    return counts


async def rejections_loop() -> None:
    await asyncio.sleep(300)
    while True:
        try:
            result = await evaluate_due()
            if result["checked"]:
                logger.info("REJECTIONS_EVALUATED %s", result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Rejected-stock evaluation failed; continuing.")
        await asyncio.sleep(LOOP_SECONDS)


# ---------------------------------------------------------------- reading

def _codes(row) -> list[str]:
    try:
        codes = json.loads(row.reasons or "[]")
    except (TypeError, ValueError):
        codes = []
    return [code for code in codes if code in REASONS] or ["other"]


async def strong_rejected(db, start: str, end: str, limit: int = 10) -> list[dict]:
    """Strong risers the radar did not accept, for subscribers: facts and the reason, no levels."""
    rows = (await db.execute(select(RejectedCandidate).where(
        RejectedCandidate.session_date >= start, RejectedCandidate.session_date <= end,
        RejectedCandidate.max_change_pct >= MOVER_MIN_PCT,
    ))).scalars().all()
    accepted = {symbol for (symbol,) in (await db.execute(select(RadarSignal.symbol).where(
        RadarSignal.session_date >= start,
        RadarSignal.session_date <= (date.fromisoformat(end) + timedelta(days=1)).isoformat(),
    ))).all()}
    best = {}
    for row in rows:
        if row.symbol not in accepted and (row.symbol not in best or row.max_change_pct > best[row.symbol].max_change_pct):
            best[row.symbol] = row
    ordered = sorted(best.values(), key=lambda row: row.max_change_pct, reverse=True)[:limit]
    return [{
        "symbol": row.symbol, "session_date": row.session_date, "price": row.price,
        "change_pct": row.max_change_pct, "reason": REASONS[_codes(row)[0]],
    } for row in ordered]


def report_by_reason(rows, published: set[tuple[str, str]]) -> dict:
    """For each rule: how many of its rejections rose first, fell first, or did neither."""
    table = {code: {"code": code, "label": label, "rejected": 0, "measured": 0, "up": 0, "down": 0, "flat": 0, "only": 0, "only_up": 0}
             for code, label in REASONS.items()}
    total = {"rejected": 0, "measured": 0, "up": 0, "down": 0, "flat": 0, "waiting": 0, "unavailable": 0}
    missed = []
    for row in rows:
        if (row.symbol, row.session_date) in published:
            continue
        codes = _codes(row)
        total["rejected"] += 1
        measured = row.first_move in {"up", "down", "none"}
        outcome = {"up": "up", "down": "down", "none": "flat"}.get(row.first_move)
        if measured:
            total["measured"] += 1
            total[outcome] += 1
        else:
            total["unavailable" if row.state == "unavailable" else "waiting"] += 1
        for code in codes:
            entry = table[code]
            entry["rejected"] += 1
            if measured:
                entry["measured"] += 1
                entry[outcome] += 1
                if len(codes) == 1:
                    # Relaxing this rule alone would have let the stock through.
                    entry["only"] += 1
                    entry["only_up"] += outcome == "up"
        if outcome == "up":
            missed.append({
                "symbol": row.symbol, "session_date": row.session_date, "ref_price": row.ref_price,
                "high_pct": row.high_pct, "low_pct": row.low_pct, "end_pct": row.end_pct,
                "next_end_pct": row.next_end_pct, "reasons": [REASONS[code] for code in codes],
            })
    missed.sort(key=lambda item: item["high_pct"] or 0, reverse=True)
    reasons = sorted((entry for entry in table.values() if entry["rejected"]), key=lambda x: x["rejected"], reverse=True)
    return {"total": total, "reasons": reasons, "missed": missed[:30], "up_pct": UP_PCT, "down_pct": DOWN_PCT,
            "small_sample": total["measured"] < 50}


async def rejection_report(db, days: int) -> dict:
    start = (datetime.now(NY).date() - timedelta(days=days - 1)).isoformat()
    rows = (await db.execute(select(RejectedCandidate).where(RejectedCandidate.session_date >= start))).scalars().all()
    published = {(symbol, day) for symbol, day in (await db.execute(select(RadarSignal.symbol, RadarSignal.session_date).where(
        RadarSignal.session_date >= start, RadarSignal.telegram_message_id.is_not(None),
    ))).all()}
    return {"days": days, "from": start, **report_by_reason(rows, published)}
