"""Isolated foundation for the SAS PRO Short Squeeze Intelligence section.

This module deliberately has no imports from the production radar, Telegram,
scheduler, or quote/technical-analysis pipelines. It is scaffolding only:
no routes, jobs, provider calls, scoring, or channel signals are registered here.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

FEATURE_FLAG = "SAS_SHORT_SQUEEZE_INTELLIGENCE_ENABLED"
_ENABLED_VALUES = frozenset({"1", "true", "yes", "on"})


def feature_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the new section is explicitly enabled; default is OFF."""
    source = os.environ if environ is None else environ
    return str(source.get(FEATURE_FLAG, "")).strip().lower() in _ENABLED_VALUES


def value_state(value: Any) -> str:
    """Distinguish unavailable data from valid numeric zero values."""
    return "missing" if value is None or value == "" else "available"


def build_snapshot_contract(
    *,
    symbol: str,
    borrow: Mapping[str, Any] | None = None,
    short_interest: Mapping[str, Any] | None = None,
    float_data: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a source-labelled, non-scored data contract for future adapters.

    Values are copied as supplied. This function intentionally does not infer
    short interest from borrow availability, or free float from shares
    outstanding. Missing values remain None and valid zeroes remain zero.
    """
    normalized_symbol = str(symbol or "").strip().upper()
    if not normalized_symbol:
        raise ValueError("رمز السهم مطلوب.")

    borrow = borrow or {}
    short_interest = short_interest or {}
    float_data = float_data or {}

    fields = {
        "borrow_fee_pct": borrow.get("borrow_fee_pct"),
        "available_shares": borrow.get("available_shares"),
        "rebate_pct": borrow.get("rebate_pct"),
        "short_interest_shares": short_interest.get("short_interest_shares"),
        "short_interest_as_of": short_interest.get("as_of"),
        "free_float_shares": float_data.get("free_float_shares"),
        "shares_outstanding": float_data.get("shares_outstanding"),
        "float_as_of": float_data.get("as_of"),
    }
    states = {name: value_state(value) for name, value in fields.items()}
    available_count = sum(state == "available" for state in states.values())

    return {
        "symbol": normalized_symbol,
        "schema_version": 1,
        "mode": "data_only",
        "fields": fields,
        "field_states": states,
        "data_completeness": round(available_count / len(states), 4),
        "scoring_enabled": False,
        "signal_generation_enabled": False,
    }

async def fetch_existing_borrow_snapshot(
    symbol: str,
    *,
    exchange: str = "nasdaq",
    fetcher=None,
) -> dict[str, Any]:
    """Adapt the existing ChartExchange/IBKR borrow service without changing it.

    The adapter is opt-in, read-only, and does not publish signals. A custom
    fetcher can be injected by tests; production imports the existing provider
    lazily so the standalone foundation does not create an import dependency
    until this feature is explicitly enabled.
    """
    if not feature_enabled():
        raise RuntimeError("قسم ضغط الشورت غير مفعل.")

    if fetcher is None:
        from .borrow_radar import fetch_borrow_data

        fetcher = fetch_borrow_data

    payload = await fetcher(symbol, exchange)
    latest = payload.get("latest") or {}
    observed_at = latest.get("updated_at") or payload.get("as_of")
    source_name = payload.get("source") or "ChartExchange / Interactive Brokers"
    source_url = payload.get("source_url")

    snapshot = build_snapshot_contract(
        symbol=symbol,
        borrow={
            "borrow_fee_pct": latest.get("borrow_fee_pct"),
            "available_shares": latest.get("available_shares"),
            "rebate_pct": latest.get("rebate_pct"),
        },
    )
    snapshot["sources"] = {
        "borrow": {
            "name": source_name,
            "url": source_url,
            "observed_at": observed_at,
            "freshness": "stale" if payload.get("stale") else "provider_reported",
            "history_count": payload.get("history_count", 0),
        }
    }
    snapshot["resolved_exchange"] = payload.get("exchange") or exchange
    snapshot["borrow_history"] = payload.get("history") or []
    snapshot["notes"] = [
        payload.get("note")
        or "الأسهم المتاحة للاقتراض ليست إجمالي مراكز البيع المكشوف."
    ]
    return snapshot


async def fetch_fmp_float_snapshot(
    symbol: str,
    *,
    api_key: str | None = None,
    client=None,
) -> dict[str, Any]:
    """Fetch current-day FMP shares-float data; no historical float is inferred."""
    if not feature_enabled():
        raise RuntimeError("قسم ضغط الشورت غير مفعل.")
    from .config import settings
    import httpx

    key = (api_key or settings.fmp_api_key or "").strip()
    if not key:
        return {"status": "unavailable", "reason": "FMP_API_KEY غير مضبوط", "source": "FMP"}
    normalized = str(symbol or "").strip().upper()
    if not normalized:
        raise ValueError("رمز السهم مطلوب.")
    url = "https://financialmodelingprep.com/stable/shares-float"
    params = {"symbol": normalized, "apikey": key}
    owns_client = client is None
    session = client or httpx.AsyncClient(timeout=12.0)
    try:
        response = await session.get(url, params=params)
        if response.status_code in (401, 402, 403, 429):
            # FMP's free plan covers only a short list of large symbols.
            return {"status": "unavailable", "reason": "خطة FMP الحالية لا تغطي هذا السهم أو بلغت حدها", "source": "FMP"}
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            await session.aclose()

    row = payload[0] if isinstance(payload, list) and payload else None
    if not isinstance(row, dict):
        return {"status": "unavailable", "reason": "لا توجد بيانات أسهم حرة من FMP", "source": "FMP"}
    return {
        "status": "available",
        "source": "Financial Modeling Prep",
        "source_url": "https://site.financialmodelingprep.com/developer/docs/stable/shares-float",
        "observed_at": row.get("date"),
        "freshness": "provider_reported_current_day",
        "free_float_pct": row.get("freeFloat"),
        "free_float_shares": row.get("floatShares"),
        "shares_outstanding": row.get("outstandingShares"),
    }


async def fetch_sec_submissions(
    cik: str,
    *,
    contact_email: str | None = None,
    client=None,
) -> dict[str, Any]:
    """Fetch SEC filing submissions for a known CIK using SEC-required User-Agent."""
    if not feature_enabled():
        raise RuntimeError("قسم ضغط الشورت غير مفعل.")
    from .sec_filings import contact_email as sec_contact_email
    import httpx

    email = (contact_email or sec_contact_email() or "").strip()
    if not email or "@" not in email:
        return {"status": "unavailable", "reason": "SEC_CONTACT_EMAIL غير مضبوط", "source": "SEC EDGAR"}
    digits = "".join(ch for ch in str(cik) if ch.isdigit())
    if not digits:
        raise ValueError("رقم CIK غير صالح.")
    padded_cik = digits.zfill(10)
    url = f"https://data.sec.gov/submissions/CIK{padded_cik}.json"
    headers = {"User-Agent": f"SAS PRO research contact {email}", "Accept-Encoding": "gzip, deflate"}
    owns_client = client is None
    session = client or httpx.AsyncClient(timeout=15.0, headers=headers)
    try:
        response = await session.get(url, headers=headers)
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            await session.aclose()
    recent = ((payload.get("filings") or {}).get("recent") or {})
    forms = recent.get("form") or []
    filing_dates = recent.get("filingDate") or []
    accession_numbers = recent.get("accessionNumber") or []
    primary_documents = recent.get("primaryDocument") or []
    filings = []
    for index, form in enumerate(forms):
        if index >= len(filing_dates) or index >= len(accession_numbers):
            continue
        filings.append({
            "form": form,
            "filing_date": filing_dates[index],
            "accession_number": accession_numbers[index],
            "primary_document": primary_documents[index] if index < len(primary_documents) else None,
        })
    return {
        "status": "available",
        "source": "SEC EDGAR",
        "source_url": url,
        "cik": padded_cik,
        "company_name": payload.get("name"),
        "filings": filings,
    }


def finra_credentials_status(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Report FINRA readiness without attempting unauthenticated or fake requests."""
    source = os.environ if environ is None else environ
    client_id = str(source.get("FINRA_CLIENT_ID", "")).strip()
    client_secret = str(source.get("FINRA_CLIENT_SECRET", "")).strip()
    return {
        "source": "FINRA Consolidated Short Interest",
        "status": "configured" if client_id and client_secret else "credentials_required",
        "credentials_present": bool(client_id and client_secret),
        "endpoint_enabled": False,
        "note": "يتطلب FINRA API credential وصلاحية Dataset؛ لم يتم تنفيذ طلب حتى التحقق من بيانات الاعتماد والشروط.",
    }

async def fetch_sec_submissions_for_symbol(
    symbol: str,
    *,
    contact_email: str | None = None,
    client=None,
) -> dict[str, Any]:
    """Resolve a ticker through SEC's official company_tickers file, then fetch submissions."""
    if not feature_enabled():
        raise RuntimeError("قسم ضغط الشورت غير مفعل.")
    from .sec_filings import contact_email as sec_contact_email
    import httpx
    email = (contact_email or sec_contact_email() or "").strip()
    if not email or "@" not in email:
        return {"status": "unavailable", "reason": "SEC_CONTACT_EMAIL غير مضبوط", "source": "SEC EDGAR"}
    ticker = str(symbol or "").strip().upper()
    if not ticker:
        raise ValueError("رمز السهم مطلوب.")
    headers = {"User-Agent": f"SAS PRO research contact {email}", "Accept-Encoding": "gzip, deflate"}
    owns_client = client is None
    session = client or httpx.AsyncClient(timeout=15.0, headers=headers)
    try:
        response = await session.get("https://www.sec.gov/files/company_tickers.json", headers=headers)
        response.raise_for_status()
        companies = response.json()
        records = companies.values() if isinstance(companies, dict) else []
        match = next((row for row in records if str(row.get("ticker", "")).upper() == ticker), None)
        if not match:
            return {"status": "unavailable", "reason": "لم يعثر SEC على CIK مطابق للرمز", "source": "SEC EDGAR", "symbol": ticker}
        cik = str(match.get("cik_str", ""))
        result = await fetch_sec_submissions(cik, contact_email=email, client=session)
        result["symbol"] = ticker
        return result
    finally:
        if owns_client:
            await session.aclose()
