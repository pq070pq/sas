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
            "freshness": "provider_reported",
            "history_count": payload.get("history_count", 0),
        }
    }
    snapshot["borrow_history"] = payload.get("history") or []
    snapshot["notes"] = [
        payload.get("note")
        or "الأسهم المتاحة للاقتراض ليست إجمالي مراكز البيع المكشوف."
    ]
    return snapshot
