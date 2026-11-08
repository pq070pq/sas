"""Evidence quality envelope for SAS PRO's existing radar analysis inputs.

This module classifies only evidence already fetched by the application. It does
not fetch data, create trading levels, or participate in the technical gate.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


_WEIGHTS = {
    "news": 20,
    "fundamentals": 20,
    "momentum": 25,
    "tipranks": 10,
    "corporate_events": 15,
    "quote": 10,
}


def _present(value: Any) -> bool:
    if value is None or value == "" or value == [] or value == {}:
        return False
    return True


def _news_status(news: list[dict]) -> tuple[str, str | None]:
    if not news:
        return "missing", None
    stamps = []
    for item in news:
        raw = item.get("datetime") if isinstance(item, dict) else None
        try:
            stamp = float(raw)
            if stamp > 0:
                stamps.append(stamp)
        except (TypeError, ValueError):
            continue
    if not stamps:
        return "available_timestamp_unknown", None
    latest = max(stamps)
    age_hours = max(0.0, (datetime.now(timezone.utc).timestamp() - latest) / 3600)
    if age_hours > 72:
        return "stale", datetime.fromtimestamp(latest, timezone.utc).isoformat()
    return "available", datetime.fromtimestamp(latest, timezone.utc).isoformat()


def build_evidence_pack(
    symbol: str,
    *,
    news: list[dict] | None = None,
    fundamentals: dict | None = None,
    market: dict | None = None,
    tipranks: dict | None = None,
    events: dict | None = None,
) -> dict[str, Any]:
    """Describe presence and quality of existing evidence without inventing data."""
    news_rows = [item for item in (news or []) if isinstance(item, dict)]
    news_status, news_timestamp = _news_status(news_rows)
    raw_blocks = {
        "news": (news_status, bool(news_rows), news_timestamp),
        "fundamentals": ("available" if _present(fundamentals) else "missing", _present(fundamentals), None),
        "momentum": ("available" if _present(market) else "missing", _present(market), None),
        "tipranks": ("available" if _present(tipranks) else "missing", _present(tipranks), None),
        "corporate_events": ("available" if _present(events) else "missing", _present(events), None),
        # Quote is intentionally missing here: analyze_stock does not receive a
        # quote object, so this layer must not infer or fetch one.
        "quote": ("not_supplied_to_ai_layer", False, None),
    }
    blocks = {}
    weighted = 0.0
    total_weight = sum(_WEIGHTS.values())
    for name, (status, present, timestamp) in raw_blocks.items():
        score = 100 if status == "available" else 75 if status == "available_timestamp_unknown" else 50 if status == "stale" else 0
        weighted += score * _WEIGHTS[name]
        blocks[name] = {
            "status": status,
            "present": present,
            "timestamp": timestamp,
            "weight": _WEIGHTS[name],
        }
    overall = round(weighted / total_weight)
    level = "good" if overall >= 80 else "usable" if overall >= 60 else "limited" if overall >= 35 else "poor"
    limitations = [
        name for name, block in blocks.items()
        if block["status"] not in {"available"}
    ]
    return {
        "version": "1.0",
        "symbol": str(symbol or "").upper().strip(),
        "overall_score": overall,
        "level": level,
        "blocks": blocks,
        "limitations": limitations,
        "decision_role": "شفافية جودة الأدلة فقط — لا يضيف أو يحذف أو يرتب فرص الرادار",
    }
