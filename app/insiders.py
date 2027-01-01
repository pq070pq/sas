"""Insider transactions from SEC Form 4 documents. Only what the filing states."""
from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from datetime import timedelta

from . import sec_filings

logger = logging.getLogger(__name__)

MAX_DOCUMENTS = 12
_CACHE_TTL = 1800
_documents: dict[str, list[dict]] = {}
_results: dict[str, tuple[float, dict]] = {}
CODES = {
    "P": "شراء من السوق", "S": "بيع في السوق", "A": "منحة أسهم من الشركة", "M": "تحويل أو ممارسة خيارات",
    "F": "خصم أسهم للضريبة", "G": "هبة", "D": "إعادة أسهم للشركة", "C": "تحويل أوراق مالية", "X": "ممارسة خيارات",
}


def _text(node, path) -> str:
    found = node.find(path) if node is not None else None
    return (found.text or "").strip() if found is not None else ""


def _number(node, path) -> float | None:
    try:
        return float(_text(node, path))
    except ValueError:
        return None


def _flag(node, path) -> bool:
    return _text(node, path).lower() in {"1", "true"}


def parse_form4(text: str, cik: int) -> list[dict]:
    """Common-stock transactions reported for this company."""
    if "<!DOCTYPE" in text[:2000] or "<!ENTITY" in text[:2000]:
        return []
    root = ET.fromstring(text)
    try:
        if int(_text(root, "issuer/issuerCik") or 0) != cik:
            return []
    except ValueError:
        return []
    owners = root.findall("reportingOwner")
    names = [_text(owner, "reportingOwnerId/rptOwnerName") for owner in owners]
    relation = owners[0].find("reportingOwnerRelationship") if owners else None
    role = _text(relation, "officerTitle") or (
        "عضو مجلس إدارة" if _flag(relation, "isDirector") else
        "مالك أكثر من 10%" if _flag(relation, "isTenPercentOwner") else "غير محدد")
    planned = _flag(root, "aff10b5One")
    rows = []
    for item in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = _text(item, "transactionCoding/transactionCode").upper()
        shares = _number(item, "transactionAmounts/transactionShares/value")
        if not code or not shares:
            continue
        price = _number(item, "transactionAmounts/transactionPricePerShare/value")
        kind = {"P": "buy", "S": "sell"}.get(code, "other")
        rows.append({
            "name": "، ".join(name for name in names if name)[:120] or "غير متوفر", "role": role[:80],
            "date": _text(item, "transactionDate/value")[:10], "code": code, "kind": kind,
            "label": CODES.get(code, f"رمز {code}"), "shares": shares,
            "price": price if price else None, "value": round(shares * price, 2) if price else None,
            "shares_after": _number(item, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"),
            "planned": planned and kind != "other",
        })
    return rows


def _raw_url(url: str) -> str:
    """The submissions list points at SEC's rendered page; the data file is one folder up."""
    head, _, name = url.rpartition("/")
    folder = head.rpartition("/")
    return f"{folder[0]}/{name}" if folder[2].lower().startswith("xsl") else url


async def insider_transactions(symbol: str, days: int = 180) -> dict:
    symbol = sec_filings._clean_symbol(symbol)
    hit = _results.get(symbol)
    if hit and time.monotonic() - hit[0] < _CACHE_TTL:
        return hit[1]
    result = {"symbol": symbol, "days": days, "available": False, "transactions": [], "complete": True,
              "buys": 0, "sells": 0, "buy_value": None, "sell_value": None}
    filings = await sec_filings._filings(symbol)
    cik = await sec_filings._cik(symbol)
    if filings is None or not cik:
        return result
    oldest = (sec_filings._today() - timedelta(days=days)).isoformat()
    forms = [row for row in filings if row["form"] == "4" and row["filed"] >= oldest and row["url"].lower().endswith(".xml")]
    result["complete"] = len(forms) <= MAX_DOCUMENTS and len(filings) < 400
    rows = []
    for filing in forms[:MAX_DOCUMENTS]:
        url = filing["url"]
        if url not in _documents:
            text = await sec_filings._get_text(_raw_url(url))
            if text is None:
                result["complete"] = False
                continue
            try:
                _documents[url] = parse_form4(text, cik)
            except ET.ParseError:
                logger.info("SEC_FORM4_UNREADABLE symbol=%s", symbol)
                result["complete"] = False
                continue
            while len(_documents) > 1500:
                _documents.pop(next(iter(_documents)))
        rows += [{**row, "filed": filing["filed"], "url": url} for row in _documents[url]]
    rows.sort(key=lambda row: (row["date"], row["filed"]), reverse=True)
    for kind, count, total in (("buy", "buys", "buy_value"), ("sell", "sells", "sell_value")):
        chosen = [row for row in rows if row["kind"] == kind]
        result[count] = len(chosen)
        # A total that silently skipped an unpriced trade would be wrong.
        if chosen and all(row["value"] is not None for row in chosen):
            result[total] = round(sum(row["value"] for row in chosen), 2)
    result.update(available=True, transactions=rows[:60])
    if result["complete"] or len(forms) > MAX_DOCUMENTS:
        _results[symbol] = (time.monotonic(), result)
        while len(_results) > 300:
            _results.pop(next(iter(_results)))
    return result
