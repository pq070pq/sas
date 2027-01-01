import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from .config import settings
from .market import macro_quote, _US_INDICES, _index_date_note, _index_is_current, _last_completed_session
from .market_calendar import market_status
from .telegram import send_message
from .db import SessionLocal, ScheduledReport
from .reporting import clock12, opening_report

RIYADH = ZoneInfo("Asia/Riyadh")
ET = ZoneInfo("America/New_York")

INTRO = """🕌 <b>اللهم صلِّ وسلم على نبينا محمد ﷺ</b>
<b>بسم الله نبدأ</b> 🤲"""

def _report_row(symbol, label, result) -> dict:
    row = {"label": label, "price": result.get("price"), "change_pct": result.get("change_pct"), "note": None}
    if symbol in _US_INDICES and row["price"]:
        note = _index_date_note(result)
        if note is None:
            row["note"] = f"تاريخ رقم {label} غير متوفر"
        elif not _index_is_current(result):
            row["note"] = f"رقم {label}: {note}"
    return row


async def _general_news(client):
    if not settings.finnhub_api_key:
        return []
    try:
        r = await client.get(
            "https://finnhub.io/api/v1/news",
            params={"category": "general", "token": settings.finnhub_api_key},
        )
        r.raise_for_status()
        rows = r.json()
        return rows if isinstance(rows, list) else []
    except Exception:
        return []

async def _economic_events(client, today):
    if not settings.finnhub_api_key:
        return []
    try:
        r = await client.get(
            "https://finnhub.io/api/v1/calendar/economic",
            params={
                "from": today.isoformat(),
                "to": today.isoformat(),
                "token": settings.finnhub_api_key,
            },
        )
        r.raise_for_status()
        payload = r.json()
        rows = payload.get("economicCalendar") or payload.get("calendar") or []
        return [x for x in rows if str(x.get("impact") or "").lower() in {"high", "3"}][:8]
    except Exception:
        return []

def _importance(item):
    text = " ".join(str(item.get(k) or "") for k in ("headline", "summary", "category")).lower()
    keywords = (
        "fed", "federal reserve", "cpi", "pce", "inflation", "jobs", "employment",
        "unemployment", "payroll", "gdp", "yield", "treasury", "oil", "iran",
        "israel", "china", "tariff", "chip", "semiconductor", "nvidia", "ai",
        "apple", "microsoft", "amazon", "tesla", "meta", "alphabet",
    )
    return sum(1 for word in keywords if word in text)

async def publish_market_brief():
    if not settings.market_brief_enabled:
        return {"sent": False, "reason": "disabled"}
    if not settings.telegram_channel_id or not settings.telegram_bot_token:
        return {"sent": False, "reason": "telegram_not_configured"}
    status = market_status()
    if status.get("holiday") or status.get("session") != "premarket":
        return {"sent": False, "reason": "not_premarket"}
    minutes = int(status.get("minutes_to_open") or 9999)
    if minutes > max(5, settings.market_brief_window_minutes) or minutes < 50:
        return {"sent": False, "reason": "outside_window"}

    key = f"market-brief:{status.get('date')}"
    async with SessionLocal() as db:
        exists = (await db.execute(select(ScheduledReport).where(ScheduledReport.report_key == key))).scalars().first()
        if exists:
            return {"sent": False, "reason": "already_sent"}

        symbols = [("SPX", "S&P 500"), ("IXIC", "ناسداك"), ("DJI", "داو جونز"), ("VIX", "VIX"),
                   ("XAU/USD", "الذهب"), ("BTC/USD", "البيتكوين")]

        async def read(symbol):
            # Same path as the app's cards: newest dated close among the sources.
            try:
                return await asyncio.wait_for(macro_quote(symbol), timeout=40) or {}
            except Exception:
                return {}

        results = await asyncio.gather(*(read(symbol) for symbol, _ in symbols))
        quotes = [(label, result) for (_, label), result in zip(symbols, results)]
        rows = {symbol: _report_row(symbol, label, result) for (symbol, label), result in zip(symbols, results)}

        async with httpx.AsyncClient(timeout=12) as client:
            news = await _general_news(client)
            events = await _economic_events(client, datetime.now(ET).date())
        news = sorted(news, key=_importance, reverse=True)[:5]

        try:
            from .scrapling_source import enrich_news_items
            news = list(await enrich_news_items(news, limit=3))
        except Exception:
            pass

        # Translate verified headlines and available summaries; keep original URLs.
        translations = {}
        try:
            from .news_translation import translate_stock_news
            translated = await translate_stock_news("MARKET", news[:5])
            translations = {str(item.get("url") or ""): item for item in translated}
        except Exception:
            translations = {}

        ai = {"enabled": False, "status": "unavailable"}
        try:
            from .ai_radar import analyze_stock
            ai_news = [{
                "headline": item.get("headline"),
                "source": item.get("source"),
                "url": item.get("url"),
                "datetime": item.get("datetime"),
                "summary": item.get("summary") or "",
            } for item in news if item.get("headline") and item.get("url") and item.get("source")]
            if ai_news:
                ai = await analyze_stock("MARKET", news=ai_news, fundamentals={}, market={
                    "session": "premarket",
                    "minutes_to_open": minutes,
                    "indices": [{"name": label, "price": q.get("price"), "change_pct": q.get("change_pct")} for label, q in quotes],
                })
        except Exception:
            pass

        items = []
        for item in news:
            translation = translations.get(str(item.get("url") or ""), {})
            headline = str(translation.get("translated_headline") or item.get("headline") or "").strip()
            if headline and item.get("url"):
                items.append({
                    "headline": headline,
                    "summary": str(translation.get("summary") or item.get("ai_summary") or "").strip(),
                    "source": item.get("source"),
                    "url": item.get("url"),
                })
        clear = lambda field: (value if (value := str(ai.get(field) or "").strip()) not in {"", "غير واضح"} else None)
        analysed = bool(ai.get("enabled")) and ai.get("status") == "ok"
        text = INTRO + "\n\n" + opening_report(
            indices=[rows[symbol] for symbol in ("SPX", "IXIC", "DJI")],
            vix=rows["VIX"],
            assets=[rows["XAU/USD"], rows["BTC/USD"]],
            close_label=_index_date_note({"datetime": _last_completed_session().isoformat()}),
            minutes=minutes,
            opens_at=clock12(datetime.now(ET).replace(hour=9, minute=30).astimezone(RIYADH)),
            news=items,
            summary=clear("headline_summary") if analysed else None,
            impact=clear("why_rising") if analysed else None,
            events=[str(x.get("event") or x.get("indicator")) for x in events if x.get("event") or x.get("indicator")],
        )
        await send_message(settings.telegram_channel_id, text)
        db.add(ScheduledReport(report_key=key))
        await db.commit()
        return {"sent": True, "key": key}
