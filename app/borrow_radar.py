"""Public ChartExchange borrow-fee data adapter for SAS PRO.

Only parses the publicly displayed Interactive Brokers borrow-fee table.
This is not short interest or a count of all outstanding short positions.
"""
import asyncio
import re
import time
from datetime import datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import httpx


class _BorrowTableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self._row = None
        self._cell = None
        self.text_parts = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_data(self, data):
        self.text_parts.append(data)
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"td", "th"} and self._row is not None and self._cell is not None:
            self._row.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None
            self._cell = None


_CACHE = {}
_CACHE_TTL = 600
_LOCKS = {}
_EXCHANGES = ("nasdaq", "nyse", "nyseamerican", "nysearca")
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; SASPRO/1.0; +https://github.com/pq070pq/sas)",
    "Accept": "text/html,application/xhtml+xml",
}
# IBKR updates every 15 minutes; four days covers a holiday weekend.
_STALE_AFTER = timedelta(days=4)


def parse_updated_at(value) -> datetime | None:
    """Read ChartExchange's New York time, e.g. ``2026-01-06 08:41:55 PM EST``."""
    match = re.search(r"(\d{4}-\d{2}-\d{2})(?:\s+(\d{1,2}:\d{2}:\d{2}\s*[AP]M))?", str(value or ""), re.IGNORECASE)
    if not match:
        return None
    try:
        text = f"{match.group(1)} {match.group(2) or '12:00:00 AM'}".upper()
        return datetime.strptime(re.sub(r"\s+", " ", text), "%Y-%m-%d %I:%M:%S %p").replace(tzinfo=ZoneInfo("America/New_York"))
    except ValueError:
        return None


def is_stale(value, now: datetime | None = None) -> bool:
    """An unreadable time is treated as stale: its age cannot be confirmed."""
    observed = parse_updated_at(value)
    return observed is None or (now or datetime.now(ZoneInfo("America/New_York"))) - observed > _STALE_AFTER


def _number(value):
    raw = str(value or "").replace(",", "").replace("%", "").strip()
    match = re.search(r"-?\d+(?:\.\d+)?", raw)
    return float(match.group(0)) if match else None


def _history_rows(rows):
    result = []
    for row in rows:
        if len(row) < 4:
            continue
        date_text = row[0].strip()
        if not re.search(r"\d{4}-\d{2}-\d{2}", date_text):
            continue
        fee = _number(row[1])
        available = _number(row[2])
        rebate = _number(row[3])
        if fee is None or available is None:
            continue
        result.append({
            "updated_at": date_text,
            "borrow_fee_pct": fee,
            "available_shares": int(available),
            "rebate_pct": rebate,
        })
    return result[:100]


def parse_borrow_page(text: str) -> tuple[dict, list[dict]] | None:
    """Latest reading and history, newest first; None when the page publishes neither."""
    parser = _BorrowTableParser()
    parser.feed(text or "")
    page_text = " ".join(" ".join(parser.text_parts).split())
    summary = re.search(
        r"As of\s+(.+?)\s*,\s*there were\s+([\d,]+)\s+shares available with a fee of\s+([\d,.]+)%",
        page_text,
        re.IGNORECASE,
    )
    oldest = datetime.min.replace(tzinfo=ZoneInfo("UTC"))
    history = sorted(_history_rows(parser.rows), key=lambda row: parse_updated_at(row["updated_at"]) or oldest, reverse=True)
    if not summary:
        return (dict(history[0]), history) if history else None
    latest = {
        "updated_at": summary.group(1).strip(),
        "available_shares": int(summary.group(2).replace(",", "")),
        "borrow_fee_pct": float(summary.group(3).replace(",", "")),
        "rebate_pct": None,
    }
    observed = parse_updated_at(latest["updated_at"])
    for row in history:
        if observed and parse_updated_at(row["updated_at"]) == observed:
            latest["rebate_pct"] = row["rebate_pct"]
            break
    return latest, history


async def fetch_borrow_data(symbol: str, exchange: str = "nasdaq"):
    symbol = str(symbol or "").strip().upper()
    exchange = str(exchange or "nasdaq").strip().lower()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", symbol):
        raise ValueError("رمز السهم غير صحيح.")
    if exchange not in _EXCHANGES:
        raise ValueError("البورصة غير مدعومة.")
    key = (exchange, symbol)
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and now < cached["expires"]:
        return dict(cached["payload"])
    lock = _LOCKS.setdefault(key, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        cached = _CACHE.get(key)
        if cached and now < cached["expires"]:
            return dict(cached["payload"])
        page = None
        # The listing venue is often chosen wrongly; try the chosen one first, then the others.
        async with httpx.AsyncClient(timeout=8, follow_redirects=True, headers=_HEADERS) as client:
            for venue in [exchange, *(name for name in _EXCHANGES if name != exchange)]:
                url = f"https://chartexchange.com/symbol/{venue}-{symbol.lower()}/borrow-fee/"
                response = await client.get(url)
                if response.status_code == 404:
                    continue
                response.raise_for_status()
                page = parse_borrow_page(response.text)
                if page:
                    exchange = venue
                    break
        if not page:
            raise LookupError("لا توجد بيانات اقتراض منشورة لهذا الرمز في ChartExchange. تحقق من الرمز.")
        latest, history = page
        stale = is_stale(latest["updated_at"])
        payload = {
            "symbol": symbol,
            "exchange": exchange.upper(),
            "source": "ChartExchange / Interactive Brokers",
            "source_url": url,
            "as_of": latest["updated_at"],
            "latest": latest,
            "history": history,
            "history_count": len(history),
            "refresh_interval_minutes": 15,
            "stale": stale,
            "note": (
                "هذه آخر قراءة منشورة وليست حالية. توقف تحديث IBKR قد يعني أنه لا توجد أسهم متاحة للاقتراض الآن."
                if stale else
                "الأسهم المتاحة للاقتراض ليست إجمالي مراكز البيع المكشوف."
            ),
        }
        _CACHE[key] = {"expires": time.monotonic() + _CACHE_TTL, "payload": payload}
        return dict(payload)
