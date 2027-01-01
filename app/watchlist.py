"""Per-subscriber watchlist with Telegram alerts for price levels and official filings.

Prices come only from Finnhub's live quote during the regular session, so alerts never spend
Twelve Data credits. Each alert is sent once until the subscriber changes the level.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import select, update

from .config import settings
from .db import SessionLocal, User, WatchlistItem
from .telegram import send_message

logger = logging.getLogger(__name__)

MAX_ITEMS = 15
CYCLE_SECONDS = 300
QUOTE_GAP_SECONDS = 1.5
MAX_SYMBOLS_PER_CYCLE = 120
_BLOCKED_SECONDS = 6 * 3600
_NO_FILING = "-"
_blocked_until: dict[int, float] = {}
_cursor = {"price": 0}


def clean_symbol(value) -> str | None:
    symbol = str(value or "").upper().strip()
    return symbol if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", symbol) else None


def nearest_levels(data) -> tuple[float | None, float | None, float | None]:
    """Last close with the first confirmed resistance above it and support below it."""
    if not isinstance(data, dict) or data.get("status") != "ok":
        return None, None, None
    try:
        price = float(data.get("price"))
    except (TypeError, ValueError):
        return None, None, None

    def levels(name):
        return [float(v) for v in data.get(name) or [] if isinstance(v, (int, float)) and v > 0]

    above = [v for v in levels("resistance_levels") if v > price]
    below = [v for v in levels("support_levels") if v < price]
    return price, min(above, default=None), max(below, default=None)


def public_item(item: WatchlistItem) -> dict:
    return {
        "symbol": item.symbol, "alert_above": item.alert_above, "alert_below": item.alert_below,
        "above_sent": item.above_sent_at is not None, "below_sent": item.below_sent_at is not None,
    }


def price_alerts(item, price: float) -> list[tuple[str, float]]:
    """Levels the live price has reached and that have not been reported yet."""
    due = []
    if item.alert_above and item.above_sent_at is None and price >= item.alert_above:
        due.append(("above", item.alert_above))
    if item.alert_below and item.below_sent_at is None and price <= item.alert_below:
        due.append(("below", item.alert_below))
    return due


def new_filings(filings, seen: str | None) -> tuple[list[dict], str | None]:
    """Filings newer than the last one seen, and the new marker. The first look only sets the marker."""
    from .sec_filings import describe_filing
    described = [row for row in (describe_filing(filing) for filing in filings or []) if row]
    marker = described[0]["url"] if described else _NO_FILING
    if not seen or marker == seen:
        return [], marker
    fresh = []
    for row in described:
        if row["url"] == seen:
            return fresh[:3], marker
        fresh.append(row)
    # The old marker left SEC's recent list: anything reported as new would be a guess.
    return (fresh[:3] if seen == _NO_FILING else []), marker


def _price_text(symbol: str, kind: str, level: float, price: float) -> str:
    action = "وصل إلى مستوى أعلى أو تجاوزه" if kind == "above" else "نزل إلى مستوى أدنى أو كسره"
    return (f"🔔 <b>{html.escape(symbol)}</b> {action}\n\n"
            f"المستوى: <b>${level:g}</b>\nالسعر الآن: <b>${price:g}</b>\n\n"
            "تنبيه من قائمة متابعتك في SAS PRO، وليس توصية.")


def _filing_text(symbol: str, filings: list[dict]) -> str:
    rows = [
        f'• <a href="{html.escape(row["url"], quote=True)}">{html.escape(row["label"])}</a>'
        f' ({html.escape(row["form"])}، {html.escape(row["filed"])})' for row in filings
    ]
    return (f"📄 إفصاح رسمي جديد لسهم <b>{html.escape(symbol)}</b>\n\n" + "\n".join(rows)
            + "\n\nالمصدر: SEC. تنبيه من قائمة متابعتك في SAS PRO.")


def is_blocked(telegram_id: int) -> bool:
    return time.monotonic() < _blocked_until.get(int(telegram_id), 0)


async def _deliver(telegram_id: int, text: str) -> bool:
    if is_blocked(telegram_id):
        return False
    try:
        await send_message(telegram_id, text)
        _blocked_until.pop(int(telegram_id), None)
        return True
    except RuntimeError as exc:
        # The person has not started the bot, or stopped it. Try again later, not every cycle.
        if re.search(r"blocked|chat not found|deactivated|can't initiate", str(exc), re.I):
            _blocked_until[int(telegram_id)] = time.monotonic() + _BLOCKED_SECONDS
        logger.info("WATCHLIST_DELIVERY_FAILED reason=%s", str(exc)[:80])
    except Exception as exc:
        logger.info("WATCHLIST_DELIVERY_FAILED reason=%s", type(exc).__name__)
    return False


async def _entitled(db, telegram_ids) -> set[int]:
    """Alerts stop with the subscription, exactly like the app itself."""
    from .admin import get_admin
    from .subscriptions import resolve_user_access
    allowed = set()
    for telegram_id in telegram_ids:
        user = (await db.execute(select(User).where(User.telegram_id == telegram_id))).scalars().first()
        if (user and (await resolve_user_access(db, user))["enabled"]) or await get_admin(telegram_id):
            allowed.add(telegram_id)
    return allowed


def _take(symbols: list[str]) -> list[str]:
    """A rotating share of the symbols, so a long list cannot exhaust the free quote allowance."""
    if len(symbols) <= MAX_SYMBOLS_PER_CYCLE:
        return symbols
    start = _cursor["price"] % len(symbols)
    _cursor["price"] = start + MAX_SYMBOLS_PER_CYCLE
    return (symbols + symbols)[start:start + MAX_SYMBOLS_PER_CYCLE]


async def _mark(item_id: int, values: dict, **unchanged) -> None:
    """Record a sent alert, unless the subscriber changed or removed it meanwhile."""
    async with SessionLocal() as db:
        query = update(WatchlistItem).where(WatchlistItem.id == item_id)
        for name, value in unchanged.items():
            query = query.where(getattr(WatchlistItem, name) == value)
        await db.execute(query.values(**values))
        await db.commit()


async def watchlist_cycle() -> dict:
    from .market_calendar import market_status
    from .sec_filings import _clean_symbol, _filings
    from .speculative_radar import _finnhub_session_quote

    async with SessionLocal() as db:
        items = (await db.execute(select(WatchlistItem))).scalars().all()
        allowed = await _entitled(db, {item.telegram_id for item in items})
        db.expunge_all()
    groups: dict[str, list[WatchlistItem]] = {}
    for item in items:
        if item.telegram_id in allowed:
            groups.setdefault(item.symbol, []).append(item)
    sent = 0

    for symbol in sorted(groups):
        filings = await _filings(_clean_symbol(symbol))
        if filings is None:
            continue
        for item in groups[symbol]:
            fresh, marker = new_filings(filings, item.filing_seen)
            if fresh and not await _deliver(item.telegram_id, _filing_text(symbol, fresh)):
                continue
            sent += bool(fresh)
            if item.filing_seen != marker:
                await _mark(item.id, {"filing_seen": marker})

    if market_status().get("session") == "regular":
        waiting = sorted(symbol for symbol, rows in groups.items() if any(
            (row.alert_above and row.above_sent_at is None) or (row.alert_below and row.below_sent_at is None)
            for row in rows
        ))
        async with httpx.AsyncClient(timeout=8) as client:
            for position, symbol in enumerate(_take(waiting)):
                if position:
                    await asyncio.sleep(QUOTE_GAP_SECONDS)
                quote = await _finnhub_session_quote(client, symbol)
                if not quote or quote.get("quote_fresh") is not True:
                    continue
                for item in groups[symbol]:
                    for kind, level in price_alerts(item, quote["price"]):
                        if await _deliver(item.telegram_id, _price_text(symbol, kind, level, quote["price"])):
                            await _mark(
                                item.id, {f"{kind}_sent_at": datetime.now(timezone.utc)}, **{f"alert_{kind}": level},
                            )
                            sent += 1
    return {"items": len(items), "symbols": len(groups), "sent": sent}


async def watchlist_loop() -> None:
    await asyncio.sleep(120)
    while True:
        try:
            if settings.telegram_bot_token:
                result = await watchlist_cycle()
                if result["items"]:
                    logger.info("WATCHLIST_CYCLE %s", result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Watchlist cycle failed; continuing.")
        await asyncio.sleep(CYCLE_SECONDS)
