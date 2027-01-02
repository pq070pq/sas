import asyncio
import json
import logging
from datetime import datetime, timezone

import httpx

from .config import settings
from .db import SessionLocal
from .market import _index_date_note, _index_is_current, _last_completed_session, _xaus_index_quote, macro_quote
from .market_calendar import market_status, next_regular_open
from .reporting import bitcoin_report, holiday_report
from .telegram import send_message

logger = logging.getLogger(__name__)

HOLIDAY_INTERVAL_MINUTES = 360
BTC_HOLIDAY_INTERVAL_MINUTES = 180
_INDICES = (("SPX", "S&P 500"), ("IXIC", "ناسداك"), ("DJI", "داو جونز"))


async def last_sent(key: str) -> datetime | None:
    """When a holiday message last went out. Stored, so a restart does not send it again."""
    from .subscriptions import setting_get
    async with SessionLocal() as db:
        value = await setting_get(db, key)
    try:
        moment = datetime.fromisoformat(str(value))
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


async def mark_sent(now: datetime, *keys: str) -> None:
    from .subscriptions import setting_set
    async with SessionLocal() as db:
        for key in keys:
            await setting_set(db, key, now.isoformat())
        await db.commit()


async def due(key: str, minutes: int, now: datetime) -> bool:
    previous = await last_sent(key)
    # One minute of slack, so a cycle that starts slightly early does not wait for the next one.
    return previous is None or (now - previous).total_seconds() >= minutes * 60 - 60


async def remembered(key: str) -> list[str]:
    from .subscriptions import setting_get
    async with SessionLocal() as db:
        value = await setting_get(db, key)
    try:
        rows = json.loads(value or "[]")
        return [str(x) for x in rows] if isinstance(rows, list) else []
    except ValueError:
        return []


async def remember(key: str, rows: list[str]) -> None:
    from .subscriptions import setting_set
    async with SessionLocal() as db:
        await setting_set(db, key, json.dumps(rows[-200:]))
        await db.commit()


def _valid_price(value) -> bool:
    try:
        return value is not None and float(value) > 0
    except (TypeError, ValueError):
        return False


async def _btc_6h_change():
    """حساب تغير بيتكوين الفعلي خلال آخر 6 ساعات عبر Binance العام."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                "https://api.binance.com/api/v3/klines",
                params={"symbol": "BTCUSDT", "interval": "1h", "limit": 7},
            )
            if r.status_code >= 400:
                return None
            rows = r.json()
            if len(rows) < 7:
                return None
            start_price = float(rows[0][1])
            end_price = float(rows[-1][4])
            if start_price <= 0:
                return None
            return ((end_price - start_price) / start_price) * 100
    except Exception:
        return None


def _closed() -> bool:
    status = market_status()
    return bool(status["holiday"] or status["session"] == "weekend")


async def _read(source, *args) -> dict:
    try:
        return await asyncio.wait_for(source(*args), timeout=45) or {}
    except Exception as exc:
        logger.info("HOLIDAY_QUOTE_FAILED args=%s error=%s", args, type(exc).__name__)
        return {}


def _index_row(label: str, quote: dict) -> dict:
    row = {"label": label, "price": quote.get("price"), "change_pct": quote.get("change_pct"), "note": None}
    if _valid_price(row["price"]) and not _index_is_current(quote):
        row["note"] = _index_date_note(quote) or "تاريخ هذا الرقم غير متوفر"
    return row


async def holiday_snapshot() -> dict:
    """Indices, VIX, gold, oil, the dollar and bitcoin from the app's own sources."""
    symbols = [symbol for symbol, _ in _INDICES] + ["VIX", "XAU/USD", "BTC/USD"]
    quotes = await asyncio.gather(
        *(_read(macro_quote, symbol) for symbol in symbols), _read(_xaus_index_quote, "WTI"),
        _read(_xaus_index_quote, "DXY"), _read(lambda: _wrap(_btc_6h_change())),
    )
    *known, oil, dollar, six_hours = quotes
    by_symbol = dict(zip(symbols, known))
    assets = [{"icon": "🥇", "unit": "$", "label": "الذهب", **_plain(by_symbol["XAU/USD"])}]
    # These two have no dated note of their own, so an older value is dropped rather than shown.
    for icon, unit, label, quote in (("🛢", "$", "النفط WTI", oil), ("💵", "", "مؤشر الدولار", dollar)):
        if _index_is_current(quote):
            assets.append({"icon": icon, "unit": unit, "label": label, **_plain(quote)})
    return {
        "indices": [_index_row(label, by_symbol[symbol]) for symbol, label in _INDICES],
        "vix": _index_row("VIX", by_symbol["VIX"]),
        "assets": assets,
        "bitcoin": {"label": "البيتكوين", **_plain(by_symbol["BTC/USD"]), "change_6h": six_hours.get("value")},
    }


def _plain(quote: dict) -> dict:
    return {"price": quote.get("price"), "change_pct": quote.get("change_pct")}


async def _wrap(awaitable) -> dict:
    return {"value": await awaitable}


async def publish_holiday_radar():
    """Every six hours while the market is closed for a weekend or a holiday."""
    if not settings.telegram_channel_id or not settings.telegram_bot_token:
        return {"sent": False, "reason": "telegram_not_configured"}
    if not _closed():
        return {"sent": False, "reason": "market_session_available"}
    now = datetime.now(timezone.utc)
    try:
        if not await due("holiday_radar_sent_at", HOLIDAY_INTERVAL_MINUTES, now):
            return {"sent": False, "reason": "interval_not_reached"}
        data = await holiday_snapshot()
        if not any(_valid_price(row.get("price")) for row in [*data["indices"], *data["assets"], data["bitcoin"]]):
            return {"sent": False, "reason": "no_real_prices"}
        text = holiday_report(
            closed_label="عطلة رسمية" if market_status()["holiday"] else "نهاية الأسبوع",
            opens_at=next_regular_open(),
            close_label=_index_date_note({"datetime": _last_completed_session().isoformat()}),
            next_hours=HOLIDAY_INTERVAL_MINUTES // 60, **data,
        )
        await send_message(settings.telegram_channel_id, text)
        # Bitcoin is in this report, so its own message waits a full interval.
        keys = ["holiday_radar_sent_at"] + (["holiday_btc_sent_at"] if _valid_price(data["bitcoin"]["price"]) else [])
        await mark_sent(now, *keys)
        return {"sent": True}
    except Exception as exc:
        logger.exception("Holiday radar failed.")
        return {"sent": False, "reason": f"failed:{type(exc).__name__}"}


async def publish_btc_holiday_update():
    """Bitcoin between two holiday reports."""
    if not settings.telegram_channel_id or not settings.telegram_bot_token:
        return {"sent": False, "reason": "telegram_not_configured"}
    if not _closed():
        return {"sent": False, "reason": "market_session_available"}
    now = datetime.now(timezone.utc)
    try:
        if not await due("holiday_btc_sent_at", BTC_HOLIDAY_INTERVAL_MINUTES, now):
            return {"sent": False, "reason": "interval_not_reached"}
        quote = await _read(macro_quote, "BTC/USD")
        if not _valid_price(quote.get("price")):
            return {"sent": False, "reason": "no_real_price"}
        await send_message(settings.telegram_channel_id, bitcoin_report(
            price=quote["price"], change_24h=quote.get("change_pct"), change_6h=await _btc_6h_change(),
            next_hours=BTC_HOLIDAY_INTERVAL_MINUTES // 60,
        ))
        await mark_sent(now, "holiday_btc_sent_at")
        return {"sent": True}
    except Exception as exc:
        logger.exception("Holiday bitcoin update failed.")
        return {"sent": False, "reason": f"failed:{type(exc).__name__}"}


def stock_radar_enabled() -> bool:
    """الرادار يعمل فقط عندما تكون هناك جلسة رصد فعلية: البري ماركت/الرئيسية/بعد الإغلاق."""
    status = market_status()
    return (
        not status["holiday"]
        and status["session"] in {"premarket", "regular", "afterhours", "night"}
    )
