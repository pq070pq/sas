"""Shared SAS PRO report presentation primitives.

Presentation-only helpers: they never fetch market data, classify signals, or
change publishing gates. Callers remain responsible for supplying verified data.
"""
from __future__ import annotations

import html
import math
from datetime import datetime
from zoneinfo import ZoneInfo

RIYADH = ZoneInfo("Asia/Riyadh")
STOCK_DISCLAIMER = "لا يعد توصية شراء أو بيع ويبقى قرار التداول وإدارة المخاطر مسؤولية المتداول ⚠️"
SHARIAH_DISCLAIMER = "🚫 شرعية السهم مسؤوليتك — تحقق منها قبل التداول ⛔"
INFO_DISCLAIMER = "⚠️ تحديث معلوماتي للسوق، وليس توصية شراء أو بيع."


def _text(value) -> str:
    return html.escape(str(value).strip(), quote=True) if value not in (None, "") else ""


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def report_header(title: str, *, subtitle: str | None = None,
                  as_of: str | None = None, session: str | None = None) -> list[str]:
    """Consistent brand/title/meta block for every SAS PRO Telegram report."""
    lines = [f"📡 <b>SAS PRO | {_text(title)}</b>"]
    if subtitle:
        lines.append(_text(subtitle))
    meta = []
    if session:
        meta.append("الجلسة: " + _text(session))
    if as_of:
        meta.append("التحديث: " + _text(as_of))
    if meta:
        lines.append("🕒 " + " • ".join(meta))
    lines.append("━━━━━━━━━━━━━━━━━━")
    return lines


def report_section(title: str) -> list[str]:
    return ["", f"▰ <b>{_text(title)}</b>"]


def report_footer(*, kind: str = "stock", shariah: bool = False) -> list[str]:
    """Consistent legal footer; asset/news briefs do not inherit stock advice."""
    lines = [""]
    if kind in {"stock", "trading"}:
        lines.append(STOCK_DISCLAIMER)
        if shariah:
            lines.append(SHARIAH_DISCLAIMER)
    else:
        lines.append(INFO_DISCLAIMER)
    lines.append("⚡ <b>SAS PRO</b>")
    return lines


def stock_identity(symbol: str, *, strategy: str | None = None,
                   status: str | None = None, price=None, change=None,
                   source: str | None = None, updated_at: str | None = None) -> list[str]:
    """Stable identity block shared by stock opportunity reports."""
    lines = [f"🔹 <b>السهم:</b> <code>{_text(str(symbol or '').upper())}</code> 🇺🇸"]
    if strategy:
        lines.append(f"🧭 <b>الاستراتيجية:</b> {_text(strategy)}")
    if status:
        lines.append(f"📍 <b>الحالة:</b> {_text(status)}")
    value = _number(price)
    if value is not None and value > 0:
        rendered = f"{chr(36)}{value:,.4f}".rstrip("0").rstrip(".")
        lines.append(f"💵 <b>السعر المرصود:</b> {rendered}")
    delta = _number(change)
    if delta is not None:
        lines.append(f"📊 <b>التغير:</b> {delta:+.2f}%")
    if source:
        lines.append(f"🔎 <b>مصدر السعر:</b> {_text(source)}")
    if updated_at:
        lines.append(f"🕒 <b>وقت تحديث السعر:</b> {_text(updated_at)}")
    return lines


def riyadh_timestamp() -> str:
    return datetime.now(RIYADH).strftime("%Y-%m-%d %H:%M") + " بتوقيت الرياض"


def report_asset_header(title: str, *, as_of: str | None = None) -> list[str]:
    """Branded header for independent macro/crypto/holiday reports."""
    return report_header(title, subtitle="رصد معلوماتي مستقل عن فرص الأسهم", as_of=as_of)
