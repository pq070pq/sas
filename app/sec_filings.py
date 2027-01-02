"""Official SEC EDGAR filings and share counts for the radar.

Keyless and free. Requests are spaced out, cached and stopped for a while when SEC
declines them. Filing dates are shown without a time of day.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from .config import settings

logger = logging.getLogger(__name__)

_MIN_INTERVAL_SECONDS = 0.2  # SEC allows at most 10 requests per second
_PAUSE_SECONDS = 600
_TICKERS_TTL = 86400
_SUBMISSIONS_TTL = 1800
_SHARES_TTL = 6 * 3600
_MISS_TTL = 900
_MAX_CACHE = 600
SHARES_MAX_AGE_DAYS = 150

_lock = asyncio.Lock()
_state = {"last": 0.0, "paused_until": 0.0, "tickers": {}, "names": {}, "tickers_at": 0.0, "warm": None}
_submissions: dict[str, tuple[float, list[dict] | None]] = {}
_shares: dict[str, tuple[float, dict | None]] = {}

ITEM_LABELS = {
    "1.01": "توقيع اتفاقية مهمة",
    "1.02": "إنهاء اتفاقية مهمة",
    "1.03": "إفلاس أو حراسة قضائية",
    "2.01": "إتمام استحواذ أو بيع أصل",
    "2.02": "إعلان نتائج مالية",
    "2.03": "التزام مالي أو اقتراض",
    "2.04": "تعجيل التزام مالي",
    "2.05": "إعادة هيكلة أو إغلاق أعمال",
    "2.06": "انخفاض قيمة أصل",
    "3.01": "إشعار شطب أو عدم استيفاء شروط الإدراج",
    "3.02": "بيع أسهم غير مسجلة",
    "3.03": "تعديل حقوق المساهمين",
    "4.01": "تغيير مراجع الحسابات",
    "4.02": "عدم الاعتماد على قوائم مالية سابقة",
    "5.01": "تغير السيطرة على الشركة",
    "5.02": "تغيير في الإدارة أو المجلس",
    "5.03": "تعديل النظام الأساسي",
    "5.07": "نتائج تصويت المساهمين",
    "7.01": "معلومات معلنة للمستثمرين",
    "8.01": "حدث آخر أعلنته الشركة",
}
FORM_LABELS = {
    "8-K": "إفصاح عن حدث جديد",
    "6-K": "إفصاح شركة أجنبية",
    "10-Q": "تقرير ربع سنوي",
    "10-K": "تقرير سنوي",
    "20-F": "تقرير سنوي لشركة أجنبية",
    "40-F": "تقرير سنوي لشركة كندية",
    "NT 10-Q": "إشعار تأخر التقرير الربعي",
    "NT 10-K": "إشعار تأخر التقرير السنوي",
    "S-1": "تسجيل طرح أوراق مالية",
    "S-3": "تسجيل طرح أوراق مالية",
    "F-1": "تسجيل طرح أوراق مالية",
    "F-3": "تسجيل طرح أوراق مالية",
    "424B": "نشرة طرح أوراق مالية",
    "25": "إشعار إلغاء إدراج",
    "25-NSE": "إشعار إلغاء إدراج",
    "SC 13D": "إفصاح ملكية كبيرة",
    "SC 13G": "إفصاح ملكية كبيرة",
    "SCHEDULE 13D": "إفصاح ملكية كبيرة",
    "SCHEDULE 13G": "إفصاح ملكية كبيرة",
}
# Filings that show new shares may have been sold since the last reported count.
_OFFERING_FORMS = {"424B1", "424B2", "424B4", "424B5"}


def contact_user_agent() -> str | None:
    """The declared identity SEC asks for, from either of the two server settings."""
    declared = str(getattr(settings, "sec_user_agent", "") or "").strip()
    if "@" in declared and not re.search(r"example\.com|your_email|configure", declared, re.I):
        return declared
    email = str(getattr(settings, "sec_contact_email", "") or "").strip()
    return f"SAS PRO research contact {email}" if "@" in email else None


def contact_email() -> str:
    match = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", contact_user_agent() or "")
    return match.group(0) if match else ""


def _today() -> date:
    return datetime.now(ZoneInfo("America/New_York")).date()


async def _get_json(url: str):
    """Parsed JSON, ``{}`` for a missing record, None when unavailable."""
    return await _request(url, lambda response: response.json(), {})


async def _get_text(url: str) -> str | None:
    return await _request(url, lambda response: response.text, None)


async def _request(url: str, read, missing):
    """One request at a time across the app; None when unavailable."""
    agent = contact_user_agent()
    if not agent:
        return None
    async with _lock:
        now = time.monotonic()
        if now < _state["paused_until"]:
            return None
        wait = _MIN_INTERVAL_SECONDS - (now - _state["last"])
        if wait > 0:
            await asyncio.sleep(wait)
        status = None
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0), headers={
                "User-Agent": agent, "Accept": "application/json, application/xml;q=0.9, text/xml;q=0.9", "Accept-Encoding": "gzip, deflate",
            }) as client:
                response = await client.get(url)
            status = response.status_code
            if status == 404:
                return missing
            response.raise_for_status()
            return read(response)
        except Exception as exc:
            logger.warning("SEC_REQUEST_FAILED path=%s status=%s error=%s", url.rsplit("/", 1)[-1], status, type(exc).__name__)
            if status in {403, 429}:
                _state["paused_until"] = time.monotonic() + _PAUSE_SECONDS
            elif status is None:
                _state["paused_until"] = time.monotonic() + 60
            return None
        finally:
            _state["last"] = time.monotonic()


def _cached(cache, symbol, ttl):
    entry = cache.get(symbol)
    if entry is None:
        return False, None
    stamp, value = entry
    if time.monotonic() - stamp >= (ttl if value is not None else _MISS_TTL):
        return False, None
    return True, value


def _store(cache, symbol, value):
    cache.pop(symbol, None)
    cache[symbol] = (time.monotonic(), value)
    while len(cache) > _MAX_CACHE:
        cache.pop(next(iter(cache)))


def _clean_symbol(symbol) -> str:
    return str(symbol or "").upper().strip().replace(".", "-")


async def _load_tickers() -> None:
    if not _state["tickers"] or time.monotonic() - _state["tickers_at"] >= _TICKERS_TTL:
        raw = await _get_json("https://www.sec.gov/files/company_tickers.json")
        if isinstance(raw, dict) and raw:
            _state["tickers"] = {
                str(row["ticker"]).upper(): int(row["cik_str"])
                for row in raw.values()
                if isinstance(row, dict) and row.get("ticker") and row.get("cik_str")
            }
            _state["names"] = {
                str(row["ticker"]).upper(): str(row.get("title") or "")
                for row in raw.values() if isinstance(row, dict) and row.get("ticker")
            }
            _state["tickers_at"] = time.monotonic()


async def _cik(symbol: str) -> int | None:
    await _load_tickers()
    return _state["tickers"].get(symbol)


def company_name(symbol: str) -> str:
    return _state["names"].get(symbol, "")


async def find_company(query: str) -> tuple[str | None, list[dict] | None]:
    """A ticker for an exact symbol or a single name match; otherwise names to choose from."""
    await _load_tickers()
    if not _state["tickers"]:
        return None, None
    symbol = _clean_symbol(query)
    if symbol in _state["tickers"]:
        return symbol, []
    words = re.sub(r"\s+", " ", str(query or "")).strip().lower()
    if len(words) < 2:
        return None, []
    found = [(ticker, name) for ticker, name in _state["names"].items() if words in name.lower()]
    found.sort(key=lambda row: (not row[1].lower().startswith(words), len(row[1])))
    if len({_state["tickers"][ticker] for ticker, _ in found if ticker in _state["tickers"]}) == 1:
        return found[0][0], []
    return None, [{"symbol": ticker, "name": name} for ticker, name in found[:8]]


def parse_submissions(payload, cik: int) -> list[dict]:
    """Recent filings, newest first, with only the fields the app uses."""
    recent = ((payload or {}).get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []

    def column(name, index):
        values = recent.get(name) or []
        return str(values[index] or "") if index < len(values) else ""

    filings = []
    for index, form in enumerate(forms[:400]):
        filed = column("filingDate", index)
        try:
            date.fromisoformat(filed)
        except ValueError:
            continue
        accession = column("accessionNumber", index).replace("-", "")
        document = column("primaryDocument", index)
        filings.append({
            "form": str(form or "").strip(), "filed": filed,
            "items": re.findall(r"\d{1,2}\.\d{2}", column("items", index)),
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}" if accession else "",
        })
    return filings


async def _filings(symbol: str) -> list[dict] | None:
    hit, value = _cached(_submissions, symbol, _SUBMISSIONS_TTL)
    if hit:
        return value
    cik = await _cik(symbol)
    payload = await _get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json") if cik else None
    value = parse_submissions(payload, cik) if payload else None
    _store(_submissions, symbol, value)
    return value


def describe_filing(filing: dict) -> dict | None:
    """Arabic label for a market-relevant filing; None for routine or ownership forms."""
    form = str(filing.get("form") or "")
    base = form.removesuffix("/A")
    label = FORM_LABELS.get(base) or (FORM_LABELS["424B"] if base.startswith("424B") else None)
    if not label or not filing.get("url"):
        return None
    if base == "8-K":
        named = [ITEM_LABELS[item] for item in filing.get("items") or [] if item in ITEM_LABELS]
        label = " + ".join(dict.fromkeys(named[:2])) or label
    if form.endswith("/A"):
        label += " (تعديل)"
    return {"form": form, "label": label, "filed": filing["filed"], "url": filing["url"], "source": "SEC EDGAR"}


def pick_latest(filings, max_age_days: int) -> dict | None:
    oldest = (_today() - timedelta(days=max_age_days)).isoformat()
    for filing in filings or []:
        if filing["filed"] >= oldest:
            described = describe_filing(filing)
            if described:
                return described
    return None


async def latest_filing(symbol: str, max_age_days: int = 30) -> dict | None:
    return pick_latest(await _filings(_clean_symbol(symbol)), max_age_days)


def parse_outstanding(payload) -> dict | None:
    """Latest total reported on a filing cover. Conflicting totals are not resolved by guessing."""
    rows = [
        row for row in (((payload or {}).get("units") or {}).get("shares") or [])
        if isinstance(row, dict) and row.get("end") and isinstance(row.get("val"), (int, float)) and row["val"] > 0
    ]
    if not rows:
        return None
    latest = max(rows, key=lambda row: (str(row["end"]), str(row.get("filed") or "")))
    same = {row["val"] for row in rows if row["end"] == latest["end"] and row.get("accn") == latest.get("accn")}
    if len(same) != 1:
        return None
    return {"shares_outstanding": float(latest["val"]), "as_of": str(latest["end"])}


async def outstanding_shares(symbol: str) -> dict | None:
    """Shares outstanding, only while recent and with no later sign of newly issued shares."""
    symbol = _clean_symbol(symbol)
    hit, value = _cached(_shares, symbol, _SHARES_TTL)
    if not hit:
        cik = await _cik(symbol)
        payload = await _get_json(
            f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/dei/EntityCommonStockSharesOutstanding.json"
        ) if cik else None
        value = parse_outstanding(payload)
        _store(_shares, symbol, value)
    if not value:
        return None
    try:
        age = (_today() - date.fromisoformat(value["as_of"])).days
    except ValueError:
        return None
    if not 0 <= age <= SHARES_MAX_AGE_DAYS:
        return None
    filings = await _filings(symbol)
    if filings is None:
        return None
    for filing in filings:
        if filing["filed"] >= value["as_of"] and (
            filing["form"].removesuffix("/A") in _OFFERING_FORMS or "3.02" in filing["items"]
        ):
            logger.info("SEC_SHARES_REJECTED symbol=%s as_of=%s later_form=%s", symbol, value["as_of"], filing["form"])
            return None
    return dict(value)


def attach_cached_filings(stocks) -> None:
    """Add the latest known filing to each card and load missing ones for the next refresh."""
    missing = []
    for stock in stocks or []:
        symbol = _clean_symbol(stock.get("symbol")) if isinstance(stock, dict) else ""
        if not symbol:
            continue
        hit, value = _cached(_submissions, symbol, _SUBMISSIONS_TTL)
        if not hit:
            missing.append(symbol)
            continue
        latest = pick_latest(value, 30)
        if latest:
            stock["latest_filing"] = latest
    task = _state["warm"]
    if missing and contact_user_agent() and (task is None or task.done()):
        _state["warm"] = asyncio.create_task(_warm(list(dict.fromkeys(missing))[:60]), name="sec-filings-warm")


async def _warm(symbols) -> None:
    for symbol in symbols:
        if time.monotonic() < _state["paused_until"]:
            return
        try:
            await _filings(symbol)
        except Exception:
            logger.exception("SEC filing lookup failed symbol=%s", symbol)
