"""Public ChartExchange borrow-fee data adapter for SAS PRO.

Only parses the publicly displayed Interactive Brokers borrow-fee table.
This is not short interest or a count of all outstanding short positions.
"""
import asyncio
import re
import time
from html.parser import HTMLParser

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


async def fetch_borrow_data(symbol: str, exchange: str = "nasdaq"):
    symbol = str(symbol or "").strip().upper()
    exchange = str(exchange or "nasdaq").strip().lower()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", symbol):
        raise ValueError("رمز السهم غير صحيح.")
    if exchange not in {"nasdaq", "nyse", "nyseamerican", "nysearca"}:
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
        url = f"https://chartexchange.com/symbol/{exchange}-{symbol.lower()}/borrow-fee/"
        headers = {
            "User-Agent": "Mozilla/5.0 (compatible; SASPRO/1.0; +https://github.com/pq070pq/sas)",
            "Accept": "text/html,application/xhtml+xml",
        }
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers=headers) as client:
            response = await client.get(url)
            if response.status_code == 404:
                raise LookupError("لم يعثر ChartExchange على صفحة الاقتراض لهذا الرمز في البورصة المحددة.")
            response.raise_for_status()
        parser = _BorrowTableParser()
        parser.feed(response.text)
        page_text = " ".join(" ".join(parser.text_parts).split())
        summary = re.search(
            r"As of\s+(.+?)\s*,\s*there were\s+([\d,]+)\s+shares available with a fee of\s+([\d,.]+)%",
            page_text,
            re.IGNORECASE,
        )
        history = _history_rows(parser.rows)
        if summary:
            latest = {
                "updated_at": summary.group(1).strip(),
                "available_shares": int(summary.group(2).replace(",", "")),
                "borrow_fee_pct": float(summary.group(3).replace(",", "")),
                "rebate_pct": None,
            }
            for item in history:
                if item["updated_at"] == latest["updated_at"]:
                    latest["rebate_pct"] = item["rebate_pct"]
                    break
        elif history:
            latest = dict(history[0])
        else:
            raise RuntimeError("تعذر استخراج بيانات الاقتراض المنشورة من صفحة ChartExchange.")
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
            "note": "الأسهم المتاحة للاقتراض ليست إجمالي مراكز البيع المكشوف. عدم وجود تحديث من IBKR قد يعني عدم توفر أسهم.",
        }
        _CACHE[key] = {"expires": now + _CACHE_TTL, "payload": payload}
        return dict(payload)
