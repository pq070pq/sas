"""Honest results of published radar signals, used by the app page and the weekly report.

Every published signal is counted in exactly one group, losses included.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from sqlalchemy import select

from .db import RadarOutcome, RadarSignal

WINDOW_EXPIRED = "انتهت مدة صلاحية الرصد دون تحقق موثوق"
SMALL_SAMPLE = 20
GROUPS = ("target", "stop", "open", "no_result", "not_counted")


def _payload(signal) -> dict:
    try:
        value = json.loads(signal.payload or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _positive(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number < float("inf") else None


def _pct(level, entry) -> float | None:
    level, entry = _positive(level), _positive(entry)
    return round((level / entry - 1) * 100, 2) if level and entry else None


def classify_signal(signal, outcome) -> dict:
    """One published signal and the level it actually reached."""
    row = {
        "symbol": str(signal.symbol or "").upper(), "session_date": signal.session_date,
        "group": "open", "target_number": 0, "running": False,
        "entry": None, "level": None, "level_pct": None,
    }
    if outcome is None:
        return row
    entry = _positive(outcome.entry_price)
    row["entry"] = entry
    targets = [value for value in (
        outcome.target1, outcome.target2, outcome.target3, outcome.target4, outcome.target5,
    ) if value is not None]
    achieved = int(outcome.achieved_target or 0)
    if achieved > 0:
        level = targets[achieved - 1] if achieved <= len(targets) else None
        row.update(group="target", target_number=achieved, level=level, level_pct=_pct(level, entry),
                   running=str(outcome.status or "").startswith("target") and achieved < len(targets))
    elif outcome.status == "failed":
        # The first stop is the published one; it only moves up after a target.
        row.update(group="stop", level=outcome.exit_level, level_pct=_pct(outcome.exit_level, entry))
    elif outcome.status != "active":
        reason = _payload(signal).get("strategy_cancel_reason")
        row["group"] = "no_result" if reason == WINDOW_EXPIRED else "not_counted"
    return row


def summarize(rows: list[dict]) -> dict:
    counts = {group: sum(row["group"] == group for row in rows) for group in GROUPS}
    decided = counts["target"] + counts["stop"]

    def average(group):
        values = [row["level_pct"] for row in rows if row["group"] == group and row["level_pct"] is not None]
        return round(sum(values) / len(values), 2) if values else None

    return {
        "published": len(rows), **counts, "decided": decided,
        "hit_rate": round(counts["target"] / decided * 100, 1) if decided else None,
        "small_sample": decided < SMALL_SAMPLE,
        "average_target_pct": average("target"), "average_stop_pct": average("stop"),
    }


async def published_results(db, start: str, end: str) -> list[dict]:
    pairs = (await db.execute(
        select(RadarSignal, RadarOutcome)
        .outerjoin(RadarOutcome, RadarOutcome.radar_signal_id == RadarSignal.id)
        .where(
            RadarSignal.telegram_message_id.is_not(None),
            RadarSignal.session_date >= start, RadarSignal.session_date <= end,
        )
        .order_by(RadarSignal.session_date.desc(), RadarSignal.created_at.desc())
    )).all()
    return [classify_signal(signal, outcome) for signal, outcome in pairs]


async def performance(db, today: date, days: int) -> dict:
    start = (today - timedelta(days=days - 1)).isoformat()
    rows = await published_results(db, start, today.isoformat())
    return {"days": days, "from": start, "to": today.isoformat(), "summary": summarize(rows), "signals": rows[:150]}


def last_week(today: date) -> tuple[str, str]:
    """Sunday to Saturday; on Saturday the week that is ending, otherwise the previous one."""
    end = today - timedelta(days=(today.weekday() - 5) % 7)
    return (end - timedelta(days=6)).isoformat(), end.isoformat()


async def weekly(db, start: str, end: str) -> dict:
    """Strongest recorded moves and the results of that week's published signals."""
    signals = (await db.execute(
        select(RadarSignal).where(RadarSignal.session_date >= start, RadarSignal.session_date <= end)
    )).scalars().all()
    best = {}
    for signal in signals:
        payload = _payload(signal)
        checks = payload.get("radar_checks") if isinstance(payload.get("radar_checks"), dict) else {}
        classification = payload.get("classification") if isinstance(payload.get("classification"), dict) else {}
        change = payload.get("live_change_pct")
        change = payload.get("change_pct") if change is None else change
        try:
            change = round(float(change), 2)
        except (TypeError, ValueError):
            continue
        symbol = str(signal.symbol or "").upper()
        if not symbol or change != change or (symbol in best and best[symbol]["change_pct"] >= change):
            continue
        best[symbol] = {
            "symbol": symbol, "session_date": signal.session_date, "change_pct": change,
            "price": _positive(payload.get("live_price")) or _positive(payload.get("price")),
            "rvol": _positive(checks.get("momentum_rvol")) or _positive(classification.get("rvol")),
        }
    results = await published_results(db, start, end)
    return {
        "from": start, "to": end, "detected": len({str(s.symbol or "").upper() for s in signals}),
        "moves": sorted(best.values(), key=lambda row: row["change_pct"], reverse=True)[:8],
        "summary": summarize(results), "signals": results[:60],
    }


def weekly_result_lines(summary: dict) -> list[str]:
    """Result section of the channel report."""
    if not summary["published"]:
        return ["• لم تُنشر إشارات في القناة هذا الأسبوع."]
    lines = [
        f"• إشارات منشورة: <b>{summary['published']}</b>",
        f"• حققت هدفًا: <b>{summary['target']}</b> | ضربت الوقف: <b>{summary['stop']}</b>",
        f"• ما زالت مفتوحة: <b>{summary['open']}</b> | انتهت دون نتيجة: <b>{summary['no_result']}</b>",
    ]
    if summary["not_counted"]:
        lines.append(f"• لم تُحسب لنقص البيانات: <b>{summary['not_counted']}</b>")
    return lines
