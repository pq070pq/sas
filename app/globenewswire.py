"""GlobeNewswire public-company newswire ingestion and Telegram publishing."""
import asyncio
import hashlib
import html
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from .config import settings
from .db import SessionLocal, Setting
from .telegram import send_message
from .reporting import report_header, report_footer, riyadh_timestamp

logger = logging.getLogger(__name__)
_LOCK = asyncio.Lock()
_LAST_RUN = 0.0
_RIYADH = ZoneInfo("Asia/Riyadh")

# GlobeNewswire's own RSS list links; selected to cover both catalysts and risks.
_FEEDS = {
    "الشركات العامة": "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies",
    "العقود التجارية": "https://www.globenewswire.com/RssFeed/subjectcode/7-Business%20Contracts/feedTitle/GlobeNewswire%20-%20Business%20Contracts",
    "الأرباح والنتائج": "https://www.globenewswire.com/RssFeed/subjectcode/13-Earnings%20Releases%20and%20Operating%20Results/feedTitle/GlobeNewswire%20-%20Earnings%20Releases%20and%20Operating%20Results",
    "الاندماج والاستحواذ": "https://www.globenewswire.com/RssFeed/subjectcode/27-Mergers%20and%20Acquisitions/feedTitle/GlobeNewswire%20-%20Mergers%20and%20Acquisitions",
    "الدعاوى الجماعية": "https://www.globenewswire.com/RssFeed/subjectcode/84-Class%20Action/feedTitle/GlobeNewswire%20-%20Class%20Action",
    "التجارب السريرية": "https://www.globenewswire.com/RssFeed/subjectcode/90-Clinical%20Study/feedTitle/GlobeNewswire%20-%20Clinical%20Study",
    "الإفصاحات التنظيمية": "https://www.globenewswire.com/RssFeed/subjectcode/10-Company%20Regulatory%20Filings/feedTitle/GlobeNewswire%20-%20Company%20Regulatory%20Filings",
    "التمويل": "https://www.globenewswire.com/RssFeed/subjectcode/17-Financing%20Agreements/feedTitle/GlobeNewswire%20-%20Financing%20Agreements",
    "تداولات المطلعين": "https://www.globenewswire.com/RssFeed/subjectcode/22-Insider%2027s%20Buy%202fSell/feedTitle/GlobeNewswire%20-%20Insider%20s%20Buy%2C%20Sell",
    "القانونية": "https://www.globenewswire.com/RssFeed/subjectcode/24-Law%2026%20Legal%20Issues/feedTitle/GlobeNewswire%20-%20Law%20and%20Legal%20Issues",
    "الإفلاس": "https://www.globenewswire.com/RssFeed/subjectcode/5-Bankruptcy/feedTitle/GlobeNewswire%20-%20Bankruptcy",
}

_POSITIVE = re.compile(r"\b(award|awarded|wins contract|contract|fda approval|fda clearance|approval|clearance|record revenue|beats estimates|acquisition|merger|partnership|collaboration|license|licensing|milestone|positive results|phase [123]|buyback|repurchase|upgrade|raises guidance|dividend increase)\b", re.I)
_NEGATIVE = re.compile(r"\b(class action|investigation|sec charges|fraud|lawsuit|delisting|non-compliance|deficiency notice|bankruptcy|going concern|offering|registered direct|atm offering|convertible note|reverse split|restatement|resigns|resignation|recall|clinical hold|misses estimates|cuts guidance|default|restructuring)\b", re.I)
_TICKER = re.compile(r"\(([A-Z][A-Z0-9.\-]{0,9})\)|\bNASDAQ:\s*([A-Z][A-Z0-9.\-]{0,9})|\bNYSE:\s*([A-Z][A-Z0-9.\-]{0,9})", re.I)

def _text(node, name):
    found = node.find("{*}" + name)
    if found is None:
        found = node.find(name)
    return (found.text or "").strip() if found is not None else ""

def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None

def _parse_feed(xml_text, category):
    root = ET.fromstring(xml_text)
    entries = root.findall(".//{*}item") or root.findall(".//{*}entry")
    rows = []
    for entry in entries:
        title = _text(entry, "title")
        link_node = entry.find("{*}link")
        link = (link_node.attrib.get("href", "") if link_node is not None else "") or _text(entry, "link")
        guid = _text(entry, "guid") or _text(entry, "id") or link
        published = _text(entry, "pubDate") or _text(entry, "published") or _text(entry, "updated")
        dt = _parse_date(published)
        if not title or not link:
            continue
        match = _TICKER.search(title)
        symbol = next((x for x in match.groups() if x), "").upper() if match else ""
        if _POSITIVE.search(title) and _NEGATIVE.search(title):
            sentiment = "مختلط"
        elif _NEGATIVE.search(title):
            sentiment = "سلبي / تحذيري"
        elif _POSITIVE.search(title):
            sentiment = "إيجابي محتمل"
        else:
            sentiment = "خبر / يحتاج تقييم"
        key = hashlib.sha256((guid or link).encode("utf-8")).hexdigest()
        rows.append({"key": key, "title": title, "url": link, "published": dt, "category": category, "symbol": symbol, "sentiment": sentiment})
    return rows

# Every caller (channel digest, site ribbon, single-stock lookup) reads the same copy of a feed,
# so one analysis no longer costs nine requests. A refusal pauses all requests to the site.
_FEED_HEADERS = {
    "User-Agent": "SAS-PRO-NewsRadar/1.0 (+https://github.com/pq070pq/sas)",
    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.5",
}
_FEED_TTL = 300
_FEED_CACHE: dict[str, tuple[float, list[dict]]] = {}
_FEED_LOCK = asyncio.Lock()
_FEED_STATE = {"paused_until": 0.0, "refusals": 0}


async def read_feeds(categories=None) -> list[dict]:
    """Return releases for the requested categories, fetching stale feeds one at a time."""
    wanted = [name for name in _FEEDS if categories is None or name in categories]

    def stale():
        now = time.monotonic()
        return [name for name in wanted if name not in _FEED_CACHE or now - _FEED_CACHE[name][0] >= _FEED_TTL]

    if stale() and time.monotonic() >= _FEED_STATE["paused_until"]:
        async with _FEED_LOCK:
            pending = stale()
            if pending and time.monotonic() >= _FEED_STATE["paused_until"]:
                async with httpx.AsyncClient(timeout=10, follow_redirects=True, headers=_FEED_HEADERS) as client:
                    for position, name in enumerate(pending):
                        if position:
                            await asyncio.sleep(0.25)
                        status = None
                        try:
                            response = await client.get(_FEEDS[name])
                            status = response.status_code
                            response.raise_for_status()
                            _FEED_CACHE[name] = (time.monotonic(), _parse_feed(response.text, name))
                            _FEED_STATE["refusals"] = 0
                        except Exception as exc:
                            logger.warning(
                                "GlobeNewswire feed failed category=%s status=%s error=%s", name, status, type(exc).__name__,
                            )
                            if status in {401, 403, 406, 429, 503}:
                                _FEED_STATE["refusals"] += 1
                                retry = response.headers.get("Retry-After", "")
                                pause = max(60, int(retry)) if retry.isdigit() else min(6 * 3600, 900 * 2 ** (_FEED_STATE["refusals"] - 1))
                                _FEED_STATE["paused_until"] = time.monotonic() + pause
                                logger.warning("GlobeNewswire paused seconds=%s status=%s", pause, status)
                                break
                            if status is None:
                                # Unreachable: do not make callers wait for the same timeout on every feed.
                                _FEED_STATE["paused_until"] = time.monotonic() + 300
                                break
    return [dict(item) for name in wanted if name in _FEED_CACHE for item in _FEED_CACHE[name][1]]


async def _load_seen(db):
    row = await db.get(Setting, "globenewswire_seen")
    if not row:
        return set(), False
    try:
        value = json.loads(row.value or "[]")
        return set(value if isinstance(value, list) else []), True
    except (TypeError, ValueError):
        return set(), True

async def _save_seen(db, seen):
    value = json.dumps(list(seen)[-1200:])
    row = await db.get(Setting, "globenewswire_seen")
    if row:
        row.value = value
    else:
        db.add(Setting(key="globenewswire_seen", value=value))

async def publish_globenewswire_news():
    """Poll all configured GlobeNewswire event feeds and publish new releases."""
    global _LAST_RUN
    if not getattr(settings, "globenewswire_enabled", True):
        return {"sent": False, "reason": "disabled"}
    if not settings.telegram_channel_id or not settings.telegram_bot_token:
        return {"sent": False, "reason": "Telegram not configured"}
    async with _LOCK:
        now_mono = time.monotonic()
        interval = max(60, int(getattr(settings, "globenewswire_interval_seconds", 180)))
        if _LAST_RUN and now_mono - _LAST_RUN < interval:
            return {"sent": False, "reason": "interval not reached"}
        _LAST_RUN = now_mono
        collected = await read_feeds()
        if not collected:
            return {"sent": False, "reason": "no feed items"}
        collected.sort(key=lambda x: x["published"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        async with SessionLocal() as db:
            seen, initialized = await _load_seen(db)
            fresh = [x for x in collected if x["key"] not in seen]
            # On first activation, establish a baseline and only publish the latest 12 hours.
            if not initialized:
                cutoff = datetime.now(timezone.utc).timestamp() - 12 * 3600
                fresh = [x for x in fresh if x["published"] and x["published"].timestamp() >= cutoff]
            fresh = fresh[:25]
            if not fresh:
                if not initialized:
                    await _save_seen(db, {x["key"] for x in collected})
                    await db.commit()
                return {"sent": False, "reason": "no new releases"}
            lines = report_header(
                "موجز الأخبار والإفصاحات",
                subtitle="رصد إخباري مستقل عن إشارات الرادار • الإيجابي والسلبي",
                as_of=riyadh_timestamp(),
            )
            lines += ["🌐 رصد الأخبار الإيجابية والسلبية", ""]
            for item in fresh:
                local_time = item["published"].astimezone(_RIYADH).strftime("%Y-%m-%d %H:%M") if item["published"] else "وقت النشر غير متاح"
                icon = "🟢" if item["sentiment"] == "إيجابي محتمل" else "🔴" if item["sentiment"] == "سلبي / تحذيري" else "🟠"
                symbol_line = f"\n🏷️ <b>الرمز:</b> {item['symbol']}" if item["symbol"] else ""
                lines += [f"{icon} <b>{html.escape(item['sentiment'])}</b> | {html.escape(item['category'])}", f"<b>{html.escape(item['title'])}</b>{symbol_line}", f"🕐 {local_time} بتوقيت الرياض", f"🔗 <a href=\"{html.escape(item['url'], quote=True)}\">المصدر والتفاصيل</a>", ""]
            lines += report_footer(kind="market")
            await send_message(settings.telegram_channel_id, "\n".join(lines))
            await _save_seen(db, seen | {x["key"] for x in fresh})
            await db.commit()
            return {"sent": True, "news": len(fresh), "feeds": len(_FEEDS)}


# Short-lived per-symbol cache used when an opportunity is about to be published.
_SYMBOL_NEWS_CACHE: dict[str, tuple[float, dict | None]] = {}


async def find_recent_news_for_symbol(symbol: str, max_age_hours: int = 72) -> dict | None:
    """Return a recent GlobeNewswire release explicitly tagged with this ticker.

    Only explicit ticker matches are accepted; company-name guesses are avoided.
    Missing feeds or unmatched tickers return None and never block the radar.
    """
    ticker = str(symbol or "").strip().upper()
    if not ticker:
        return None
    cached = _SYMBOL_NEWS_CACHE.get(ticker)
    if cached and time.monotonic() - cached[0] < 300:
        return cached[1]

    # Relevant corporate catalyst and risk feeds; keep the lookup bounded.
    selected = {
        key: value for key, value in _FEEDS.items()
        if key in {"الشركات العامة", "العقود التجارية", "الأرباح والنتائج",
                   "الاندماج والاستحواذ", "الدعاوى الجماعية", "التجارب السريرية",
                   "الإفصاحات التنظيمية", "التمويل", "الإفلاس"}
    }
    found = []
    try:
        batches = [await read_feeds(selected)]
        cutoff = datetime.now(timezone.utc).timestamp() - max(1, int(max_age_hours)) * 3600
        for batch in batches:
            for item in batch:
                published = item.get("published")
                if item.get("symbol") == ticker and published and published.timestamp() >= cutoff:
                    found.append(item)
        found.sort(key=lambda item: item["published"], reverse=True)
    except Exception:
        logger.exception("GlobeNewswire related-news lookup failed symbol=%s", ticker)

    result = None
    if found:
        item = found[0]
        result = {
            "title": item["title"],
            "url": item["url"],
            "published": item["published"],
            "sentiment": item["sentiment"],
            "category": item["category"],
        }
    _SYMBOL_NEWS_CACHE[ticker] = (time.monotonic(), result)
    return result


# Independent cache for the website's market-news ribbon. This does not touch
# Telegram deduplication state and never sends messages to the channel.
_MARKET_RIBBON_CACHE: dict[str, object] = {"at": 0.0, "items": []}
_MARKET_RIBBON_TTL = 180


async def fetch_market_ribbon_news(limit: int = 12, max_age_hours: int = 72) -> list[dict]:
    """Return recent GlobeNewswire releases in the website market-ribbon schema."""
    now_mono = time.monotonic()
    cached_items = _MARKET_RIBBON_CACHE.get("items")
    if isinstance(cached_items, list) and now_mono - float(_MARKET_RIBBON_CACHE.get("at") or 0) < _MARKET_RIBBON_TTL:
        return cached_items[:max(1, min(24, int(limit)))]

    selected = {
        key: value for key, value in _FEEDS.items()
        if key in {
            "الشركات العامة", "العقود التجارية", "الأرباح والنتائج",
            "الاندماج والاستحواذ", "الدعاوى الجماعية",
            "الإفصاحات التنظيمية", "التمويل", "الإفلاس",
        }
    }
    collected = []
    try:
        batches = [await read_feeds(selected)]
        cutoff = datetime.now(timezone.utc).timestamp() - max(1, int(max_age_hours)) * 3600
        seen = set()
        for batch in batches:
            for item in batch:
                published = item.get("published")
                url = str(item.get("url") or "").strip()
                title = str(item.get("title") or "").strip()
                if not title or not url.startswith("https://") or not published or published.timestamp() < cutoff:
                    continue
                key = item.get("key") or url
                if key in seen:
                    continue
                seen.add(key)
                collected.append({
                    "headline": title,
                    "source": "GlobeNewswire",
                    "url": url,
                    "datetime": int(published.timestamp()),
                    "summary": "",
                    "category": item.get("category") or "أخبار الشركات",
                    "related": item.get("symbol") or "",
                    "provider": "GlobeNewswire",
                    "sentiment": item.get("sentiment") or "خبر / يحتاج تقييم",
                })
    except Exception:
        logger.exception("GlobeNewswire market-ribbon collection failed")

    collected.sort(key=lambda row: int(row.get("datetime") or 0), reverse=True)
    result = collected[:max(1, min(24, int(limit)))]
    _MARKET_RIBBON_CACHE.update({"at": now_mono, "items": result})
    return result
