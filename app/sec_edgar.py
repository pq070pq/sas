"""Small cached SEC EDGAR submissions client. This is enrichment only, never a radar gate."""
import asyncio
import time
from datetime import datetime, timezone

import httpx

from .config import settings

_TICKERS = {}
_TICKERS_AT = 0.0
_CACHE = {}
_LOCK = asyncio.Lock()


def _headers():
    email = str(getattr(settings, "sec_contact_email", "") or "").strip()
    return {
        "Accept": "application/json",
        "User-Agent": f"SAS PRO research contact {email}",
    }


def _latest_fact(facts, tags, *, instant=False):
    """Return the latest reported US-GAAP fact with its unit and filing period."""
    for tag in tags:
        node = (facts or {}).get(tag)
        if not isinstance(node, dict):
            continue
        units = node.get("units") or {}
        candidates = []
        for unit, rows in units.items():
            for row in rows or []:
                if not isinstance(row, dict) or row.get("form") not in {"10-K", "10-Q", "20-F", "40-F"}:
                    continue
                if not row.get("end") or row.get("val") is None:
                    continue
                if instant and row.get("start"):
                    continue
                if not instant and not row.get("start"):
                    continue
                candidates.append((str(row.get("end")), str(row.get("filed") or ""), row, unit))
        if candidates:
            _, _, row, unit = max(candidates, key=lambda x: (x[0], x[1]))
            try:
                return {
                    "value": float(row["val"]),
                    "unit": unit,
                    "period_end": row.get("end"),
                    "filed": row.get("filed"),
                    "form": row.get("form"),
                    "frame": row.get("frame"),
                }
            except (TypeError, ValueError):
                continue
    return None


def _extract_company_fundamentals(payload):
    """Extract a conservative, source-traceable snapshot from SEC companyfacts."""
    facts = ((payload or {}).get("facts") or {}).get("us-gaap") or {}
    definitions = {
        "revenue": (("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"), False),
        "net_income": (("NetIncomeLoss", "ProfitLoss"), False),
        "total_assets": (("Assets",), True),
        "total_liabilities": (("Liabilities",), True),
        "cash_and_equivalents": (("CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"), True),
        "long_term_debt": (("LongTermDebtCurrent", "LongTermDebtNoncurrent", "LongTermDebt"), True),
        "stockholders_equity": (("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"), True),
        "operating_cash_flow": (("NetCashProvidedByUsedInOperatingActivities",), False),
        "diluted_shares": (("WeightedAverageNumberOfDilutedSharesOutstanding",), False),
    }
    out = {}
    for key, (tags, instant) in definitions.items():
        value = _latest_fact(facts, tags, instant=instant)
        if value:
            out[key] = value
    revenue = (out.get("revenue") or {}).get("value")
    net_income = (out.get("net_income") or {}).get("value")
    equity = (out.get("stockholders_equity") or {}).get("value")
    liabilities = (out.get("total_liabilities") or {}).get("value")
    if revenue not in (None, 0) and net_income is not None:
        out["net_margin_pct"] = round(net_income / revenue * 100, 2)
    if equity not in (None, 0) and liabilities is not None:
        out["liabilities_to_equity"] = round(liabilities / equity, 3)
    periods = [v.get("period_end") for v in out.values() if isinstance(v, dict) and v.get("period_end")]
    return {
        "available": bool(out),
        "source": "SEC EDGAR Company Facts (US-GAAP)",
        "period_end": max(periods) if periods else None,
        "metrics": out,
        "note": "Reported values as filed; tags and reporting periods can differ by issuer. Not real-time market data.",
    }


async def sec_company_intelligence(symbol: str):
    symbol = str(symbol or "").strip().upper()
    email = str(getattr(settings, "sec_contact_email", "") or "").strip()
    if not symbol or not email:
        return {"available": False, "status": "disabled", "filings": []}

    cached = _CACHE.get(symbol)
    if cached and time.monotonic() - cached[0] < 3600:
        return dict(cached[1])

    try:
        global _TICKERS, _TICKERS_AT
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0)) as client:
            if not _TICKERS or time.monotonic() - _TICKERS_AT > 86400:
                async with _LOCK:
                    if not _TICKERS or time.monotonic() - _TICKERS_AT > 86400:
                        response = await client.get(
                            "https://www.sec.gov/files/company_tickers.json",
                            headers=_headers(),
                        )
                        response.raise_for_status()
                        raw = response.json()
                        _TICKERS = {
                            str(item["ticker"]).upper(): int(item["cik_str"])
                            for item in raw.values()
                            if isinstance(item, dict) and item.get("ticker") and item.get("cik_str")
                        }
                        _TICKERS_AT = time.monotonic()

            cik = _TICKERS.get(symbol)
            if not cik:
                return {"available": False, "status": "not_found", "symbol": symbol, "filings": []}

            response = await client.get(
                f"https://data.sec.gov/submissions/CIK{cik:010d}.json",
                headers=_headers(),
            )
            response.raise_for_status()
            recent = (response.json().get("filings") or {}).get("recent") or {}
            company_facts = {
                "available": False,
                "source": "SEC EDGAR Company Facts (US-GAAP)",
                "period_end": None,
                "metrics": {},
                "note": "Company Facts data is temporarily unavailable.",
            }
            try:
                facts_response = await client.get(
                    f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json",
                    headers=_headers(),
                )
                facts_response.raise_for_status()
                company_facts = _extract_company_fundamentals(facts_response.json())
            except Exception as facts_exc:
                # Financial enrichment is optional; preserve the filing feed if Company Facts fails.
                company_facts["status"] = type(facts_exc).__name__

        forms = recent.get("form") or []
        dates = recent.get("filingDate") or []
        accessions = recent.get("accessionNumber") or []
        documents = recent.get("primaryDocument") or []
        allowed = {"4", "8-K", "10-Q", "10-K", "S-1", "S-3", "424B5", "13D", "13G"}
        filings = []
        for index, form in enumerate(forms):
            if form not in allowed or index >= len(dates):
                continue
            accession = str(accessions[index] if index < len(accessions) else "").replace("-", "")
            document = documents[index] if index < len(documents) else ""
            url = (
                f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"
                if accession and document else ""
            )
            filings.append({"form": form, "filed": dates[index], "url": url})
            if len(filings) == 10:
                break

        result = {
            "available": True,
            "status": "ok",
            "symbol": symbol,
            "cik": f"{cik:010d}",
            "filings": filings,
            "fundamentals": company_facts,
            "source": "SEC EDGAR",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "interpretation": "Form type alone does not prove insider selling or dilution.",
        }
        _CACHE[symbol] = (time.monotonic(), result)
        return result
    except Exception as exc:
        return {
            "available": False,
            "status": "error",
            "symbol": symbol,
            "filings": [],
            "reason": type(exc).__name__,
        }
