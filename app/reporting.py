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
HOLIDAY_DISCLAIMER = "⚠️ تحديث لوضع السوق، وليس توصية شراء أو بيع"
INFO_DISCLAIMER = "⚠️ تحديث معلوماتي للسوق، وليس توصية شراء أو بيع."


def _text(value) -> str:
    return html.escape(str(value).strip(), quote=True) if value not in (None, "") else ""


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def clock12(moment: datetime) -> str:
    """12-hour time with the Arabic day half, e.g. ``5:40 م``."""
    return f"{moment.hour % 12 or 12}:{moment:%M} {'ص' if moment.hour < 12 else 'م'}"


def riyadh_datetime(moment: datetime) -> str:
    """Riyadh date and 12-hour time. A stored time without a zone is UTC."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo("UTC"))
    moment = moment.astimezone(RIYADH)
    return f"{moment:%Y-%m-%d} {clock12(moment)}"


def _format_market_timestamp(value) -> str:
    """Render provider epoch timestamps as readable Riyadh-local time."""
    if value in (None, ""):
        return ""
    raw = str(value).strip()
    try:
        numeric = float(raw)
        if math.isfinite(numeric):
            # Provider timestamps may be seconds or milliseconds.
            epoch = numeric / 1000.0 if abs(numeric) >= 1_000_000_000_000 else numeric
            return riyadh_datetime(datetime.fromtimestamp(epoch, RIYADH)) + " بتوقيت الرياض"
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return riyadh_datetime(parsed) + " بتوقيت الرياض"
    except (TypeError, ValueError, OverflowError):
        pass
    return raw


def report_header(title: str, *, subtitle: str | None = None,
                  as_of: str | None = None, session: str | None = None) -> list[str]:
    """Consistent brand/title/meta block for every SAS PRO Telegram report."""
    lines = [f"📡 <b>{_text(title)} | SAS PRO</b>"]
    if subtitle:
        lines.append(_text(subtitle))
    meta = []
    if session:
        meta.append("الجلسة: " + _text(session))
    if as_of:
        meta.append("التحديث: " + _text(as_of))
    if meta:
        lines.append("🕒 " + " • ".join(meta))
    lines.append("")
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
    formatted_updated_at = _format_market_timestamp(updated_at)
    if formatted_updated_at:
        lines.append(f"🕒 <b>وقت تحديث السعر:</b> {_text(formatted_updated_at)}")
    return lines


def riyadh_timestamp() -> str:
    return riyadh_datetime(datetime.now(RIYADH)) + " بتوقيت الرياض"


def report_asset_header(title: str, *, as_of: str | None = None) -> list[str]:
    """Branded header for independent macro/crypto/holiday reports."""
    return report_header(title, as_of=as_of)


# --- Approved Telegram report templates (2026-12-21) -----------------------

_ORDINALS = ("الأول", "الثاني", "الثالث", "الرابع", "الخامس")
_KEYCAPS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣")


def report_clock(value: datetime | None = None) -> str:
    """Riyadh date and 12-hour time, computed when called (never at import)."""
    moment = value or datetime.now(RIYADH)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo("UTC"))
    moment = moment.astimezone(RIYADH)
    return f"{moment:%Y-%m-%d} • {clock12(moment)}"


def price_text(value) -> str:
    number = _number(value)
    if number is None or number <= 0:
        return "غير متوفر"
    return f"{number:,.2f}$" if number >= 1 else f"{number:.4f}$"


def return_text(level, entry) -> str:
    """Describe a move from entry in words, so signs never flip in RTL text."""
    level, entry = _number(level), _number(entry)
    if level is None or entry is None or entry <= 0:
        return "العائد غير محسوب"
    change = (level / entry - 1) * 100
    if abs(change) < 0.05:
        return "بدون تغير"
    return f"{'ربح' if change > 0 else 'خسارة'} {abs(change):.1f}%"


def amount_text(value) -> str | None:
    number = _number(value)
    if number is None or number <= 0:
        return None
    for size, name in ((1e9, "مليار"), (1e6, "مليون"), (1e3, "ألف")):
        if number >= size:
            return f"{number / size:.1f} {name}"
    return f"{number:.0f}"


def _ordinal(index: int) -> str:
    return _ORDINALS[index - 1] if 1 <= index <= len(_ORDINALS) else str(index)


def opportunity_report(symbol, *, entry, targets=(), stop=None, target_basis=None,
                       stop_basis=None, dollar_volume=None, volume=None, rvol=None,
                       signal=None, extra=(), current_price=None, achieved=0,
                       state="confirmed", as_of=None) -> str:
    """Opportunity message; also re-rendered in place when its state changes."""
    title = {
        "confirmed": "🚨 <b>فرصة مؤكدة | SAS PRO</b>",
        "watch": "👀 <b>سهم تحت المراقبة | SAS PRO</b>",
        "update": "🔄 <b>تحديث فرصة | SAS PRO</b>",
        "target": f"✅ <b>تحقق الهدف {_ordinal(achieved)} | SAS PRO</b>",
        "stopped": "🛑 <b>فرصة مغلقة عند الوقف | SAS PRO</b>",
        "expired": "⌛ <b>فرصة منتهية الصلاحية | SAS PRO</b>",
    }[state]
    lines = [title, "", f"🏷 <b>السهم:</b> <code>{_text(str(symbol or '').upper())}</code>",
             f"💵 <b>الدخول:</b> {price_text(entry)}"]
    if current_price is not None:
        lines.append(f"💲 <b>السعر الآن:</b> {price_text(current_price)}")
    lines += [f"🕒 <b>الوقت:</b> {report_clock(as_of)}", ""]
    levels = [level for level in (_number(x) for x in targets or ()) if level and level > 0][:5]
    if levels:
        lines.append("🎯 <b>الهدف</b>" if len(levels) == 1 else "🎯 <b>الأهداف</b>")
        for index, level in enumerate(levels, 1):
            mark = "✅" if index <= achieved else _KEYCAPS[index - 1]
            lines.append(f"{mark} <b>{price_text(level)}</b> | {return_text(level, entry)}")
        if target_basis:
            lines.append(f"📍 {_text(target_basis)}")
    else:
        lines.append("🎯 <b>الهدف:</b> غير متوفر")
    lines.append("")
    if _number(stop):
        lines.append(f"🛑 <b>الوقف:</b> {price_text(stop)} | {return_text(stop, entry)}")
        if stop_basis:
            lines.append(f"📍 {_text(stop_basis)}")
    else:
        lines.append("🛑 <b>الوقف:</b> غير متوفر")
    confirmation = []
    if amount_text(dollar_volume):
        confirmation.append(f"💧 <b>السيولة:</b> {amount_text(dollar_volume)}$")
    if amount_text(volume):
        confirmation.append(f"📦 <b>حجم التداول:</b> {amount_text(volume)} سهم")
    if _number(rvol) and _number(rvol) > 0:
        confirmation.append(f"🔥 <b>الحجم النسبي:</b> {_number(rvol):.1f} ضعف المعتاد")
    if signal:
        confirmation.append(f"📈 <b>الإشارة:</b> {_text(signal)}")
    if confirmation:
        lines += ["", "📊 <b>التأكيد</b>"] + confirmation
    if extra:
        lines += [""] + list(extra)
    return "\n".join(lines + report_footer(kind="stock"))


def rejected_mover_report(symbol, *, price, change_pct, reason, volume=None, rvol=None) -> str:
    """A strong riser the radar did not accept: same layout as an opportunity, without any levels."""
    lines = ["⚠️ <b>صعود قوي خارج شروط الرادار | SAS PRO</b>", "",
             f"🏷 <b>السهم:</b> <code>{_text(str(symbol or '').upper())}</code>",
             f"💲 <b>السعر الآن:</b> {price_text(price)}",
             f"📈 <b>الصعود اليوم:</b> {float(change_pct):+.1f}%",
             f"🕒 <b>الوقت:</b> {report_clock()}", "",
             f"🚫 <b>سبب عدم الاعتماد:</b> {_text(reason)}"]
    facts = []
    if amount_text(volume):
        facts.append(f"📦 <b>حجم التداول:</b> {amount_text(volume)} سهم")
    if _number(rvol) and _number(rvol) > 0:
        facts.append(f"🔥 <b>الحجم النسبي:</b> {_number(rvol):.1f} ضعف المعتاد")
    if facts:
        lines += ["", *facts]
    lines += ["", "ℹ️ للعلم فقط: ليست فرصة معتمدة، ولا يوجد لها دخول أو هدف أو وقف."]
    return "\n".join(lines + report_footer(kind="stock"))


def move_text(change) -> str:
    """Daily move in words with a colour, so a minus sign never flips in RTL text."""
    change = _number(change)
    if change is None:
        return ""
    if abs(change) < 0.005:
        return "⚪ بدون تغير"
    return f"{'🟢 ارتفاع' if change > 0 else '🔴 انخفاض'} {abs(change):.2f}%"


def _vix_reading(level: float) -> str:
    """Customary reading bands; a description of the level, not a forecast."""
    if level < 15:
        return "هدوء في السوق"
    if level < 20:
        return "قلق معتاد"
    if level < 30:
        return "قلق مرتفع"
    return "خوف شديد"


def _closing_summary(indices) -> str | None:
    moves = [_number(row.get("change_pct")) for row in indices]
    if len(moves) < 3 or any(move is None for move in moves):
        return None
    down, up = sum(move < 0 for move in moves), sum(move > 0 for move in moves)
    if down == len(moves):
        return "أغلقت المؤشرات الثلاثة على انخفاض"
    if up == len(moves):
        return "أغلقت المؤشرات الثلاثة على ارتفاع"
    return "إغلاق متباين بين المؤشرات"


def opening_report(*, indices, close_label, minutes, opens_at, vix=None, assets=(),
                   news=(), summary=None, impact=None, events=(), as_of=None) -> str:
    """Pre-open channel report. Rows without a real price are left out, never filled in."""
    def value_line(row, unit=""):
        line = f"<b>{_text(row['label'])}:</b> {_number(row['price']):,.2f}{unit}"
        if move_text(row.get("change_pct")):
            line += f" | {move_text(row['change_pct'])}"
        return line + (f"\n⚠️ {_text(row['note'])}" if row.get("note") else "")

    def build(details: bool) -> str:
        lines = ["🔔 <b>تقرير ما قبل الافتتاح | SAS PRO</b>", "",
                 f"🕒 <b>الوقت:</b> {report_clock(as_of)}",
                 f"⏳ <b>الافتتاح:</b> {_text(opens_at)} بتوقيت الرياض | بعد {int(minutes)} دقيقة"]
        shown = [row for row in indices if _number(row.get("price"))]
        fear = vix if vix and _number(vix.get("price")) else None
        if shown or fear:
            lines += ["", "📊 <b>مؤشرات السوق</b>", f"🗓 {_text(close_label)}"]
            lines += ["▫️ " + value_line(row) for row in shown]
        reading = _closing_summary(shown)
        if reading:
            lines.append(f"🧭 <b>الخلاصة:</b> {reading}")
        if fear:
            # A rising VIX means more fear, so it must not look like good news in green.
            line = value_line({**fear, "label": "مؤشر الخوف VIX"}).replace("🟢", "🔺").replace("🔴", "🔻")
            lines += ["", "🌡 " + line, f"📍 القراءة: {_vix_reading(_number(fear['price']))}"]
        others = [row for row in assets if _number(row.get("price"))]
        if others:
            lines += ["", "🌍 <b>الذهب والبيتكوين</b>"] + ["▫️ " + value_line(row, "$") for row in others]
        lines += ["", "📰 <b>أهم الأخبار</b>"]
        if summary:
            lines.append(f"💡 {_text(summary)}")
        if impact:
            lines.append(f"🎯 <b>التأثير:</b> {_text(impact)}")
        for index, item in enumerate(list(news)[:3], 1):
            title = str(item["headline"])[:180]
            if index > 1 or summary or impact:
                lines.append("")
            lines.append(f"{_KEYCAPS[index - 1]} <b>{_text(title)}</b>")
            if details and item.get("summary"):
                lines.append(_text(str(item["summary"])[:220]))
            lines.append(f"🔗 <a href=\"{_text(item['url'])}\">{_text(item.get('source') or 'المصدر')}</a>")
        if not news:
            lines.append("لا يوجد خبر موثوق متاح الآن")
        if events:
            lines += ["", "📅 <b>بيانات اقتصادية اليوم</b>"] + [f"▫️ {_text(str(name)[:120])}" for name in list(events)[:5]]
        return "\n".join(lines + report_footer(kind="market"))

    text = build(True)
    # Telegram refuses a message above 4096 characters.
    return text if len(text) <= 3900 else build(False)


_AR_DAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
_AR_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")


def riyadh_day_clock(moment: datetime) -> str:
    """``الاثنين 4 يناير، 5:30 م`` in Riyadh time."""
    moment = moment.astimezone(RIYADH)
    return f"{_AR_DAYS[moment.weekday()]} {moment.day} {_AR_MONTHS[moment.month - 1]}، {clock12(moment)}"


def _quote_line(mark: str, row, unit: str = "") -> str:
    """One aligned row: mark, name, price, move. The price sits in its own left-to-right run."""
    change = _number(row.get("change_pct"))
    move = "" if change is None else " بدون تغير" if abs(change) < 0.005 else f" \u2067{'▲' if change > 0 else '▼'} {abs(change):.2f}%\u2069"
    # Direction marks keep name, price and move in this order even when the name is Latin.
    line = f"\u200f{mark} <b>{_text(row['label'])}</b>\u200f  \u2066<code>{unit}{_number(row['price']):,.2f}</code>\u2069 {move}".rstrip()
    return line + (f"\n⚠️ {_text(row['note'])}\n" if row.get("note") else "")


def _colour(row) -> str:
    change = _number(row.get("change_pct"))
    return "⚪" if change is None or abs(change) < 0.005 else "🟢" if change > 0 else "🔴"


def holiday_report(*, closed_label, opens_at, close_label, indices, vix=None, assets=(), bitcoin=None,
                   next_hours=6, as_of=None) -> str:
    """Weekend and holiday channel report. A row without a real, current price is left out."""
    rule = "━━━━━━━━━━━━━━"
    priced = lambda rows: [row for row in rows if row and _number(row.get("price"))]
    lines = ["🌙 <b>رادار العطلات | SAS PRO</b>", f"🗓 {riyadh_day_clock(as_of or datetime.now(RIYADH))}", "",
             f"🇺🇸 <b>السوق الأمريكي مغلق</b> — {_text(closed_label)}",
             f"⏳ <b>الافتتاح:</b> {riyadh_day_clock(opens_at)}"]
    shown = priced(indices)
    if shown:
        lines += ["", rule, "📊 <b>المؤشرات الأمريكية</b>", f"🚧 {_text(close_label)}"]
        lines += [_quote_line(_colour(row), row) for row in shown]
        reading = _closing_summary(shown)
        if reading:
            lines.append(f"🧭 {reading}")
    if priced([vix]):
        level = _number(vix["price"])
        mark = "🟢" if level < 15 else "🟡" if level < 20 else "🟠" if level < 30 else "🔴"
        filled = max(1, min(10, round(level / 4)))
        lines += ["", rule, "🌡 <b>مؤشر الخوف</b>",
                  _quote_line(mark, vix), f"📌 {_vix_reading(level)}", "▰" * filled + "▱" * (10 - filled)]
    others = priced(assets)
    if others or priced([bitcoin]):
        lines += ["", rule, "🌍 <b>الأصول العالمية</b>"]
        lines += [_quote_line(row["icon"], row, row.get("unit", "")) for row in others]
        if priced([bitcoin]):
            lines.append(_quote_line("🪙", bitcoin, "$"))
            move = _number(bitcoin.get("change_6h"))
            if move is not None:
                strong = " ⚡ حركة قوية" if abs(move) >= 3 else ""
                lines.append(f"⏱ آخر 6 ساعات: {'▲' if move > 0 else '▼' if move < 0 else '⏸'} {abs(move):.2f}%{strong}")
    lines += ["", rule, f"🔄 التحديث القادم بعد {int(next_hours)} ساعات"]
    return "\n".join([*lines, HOLIDAY_DISCLAIMER])


def bitcoin_report(*, price, change_24h=None, change_6h=None, next_hours=3, as_of=None) -> str:
    row = {"label": "البيتكوين", "price": price, "change_pct": change_24h}
    day = _number(change_24h)
    lines = ["🪙 <b>رصد البيتكوين | SAS PRO</b>", f"🗓 {riyadh_day_clock(as_of or datetime.now(RIYADH))}", "",
             _quote_line(_colour(row), {**row, "change_pct": None}, "$")]
    if day is not None:
        lines.append(f"📆 آخر 24 ساعة: {'▲' if day > 0 else '▼' if day < 0 else '⏸'} {abs(day):.2f}%")
    move = _number(change_6h)
    if move is not None:
        lines.append(f"⏱ آخر 6 ساعات: {'▲' if move > 0 else '▼' if move < 0 else '⏸'} {abs(move):.2f}%" + (" ⚡ حركة قوية" if abs(move) >= 3 else ""))
    lines += ["", f"🔄 التحديث القادم بعد {int(next_hours)} ساعات"]
    return "\n".join([*lines, HOLIDAY_DISCLAIMER])


def target_hit_report(symbol, *, entry, index, target, price, next_target=None) -> str:
    lines = [f"✅ <b>تحقق الهدف {_ordinal(index)} | SAS PRO</b>", "",
             f"🏷 <b>السهم:</b> <code>{_text(str(symbol or '').upper())}</code>",
             f"💵 <b>الدخول:</b> {price_text(entry)}",
             f"🎯 <b>الهدف:</b> {price_text(target)}",
             f"💲 <b>السعر المرصود:</b> {price_text(price)}",
             f"💰 <b>من الدخول إلى الهدف:</b> {return_text(target, entry)}",
             f"🕒 <b>الوقت:</b> {report_clock()}", "",
             f"⏳ <b>الهدف القادم:</b> {price_text(next_target)}" if next_target is not None
             else "🏆 اكتملت أهداف الفرصة"]
    return "\n".join(lines + report_footer(kind="stock"))


def stop_hit_report(symbol, *, entry, stop, price) -> str:
    lines = ["🛑 <b>إغلاق الفرصة | SAS PRO</b>", "",
             f"🏷 <b>السهم:</b> <code>{_text(str(symbol or '').upper())}</code>",
             f"💵 <b>الدخول:</b> {price_text(entry)}",
             f"🛑 <b>الوقف:</b> {price_text(stop)}",
             f"🔻 <b>السعر المرصود:</b> {price_text(price)}",
             f"📉 <b>النتيجة:</b> {return_text(price, entry)}",
             f"🕒 <b>الوقت:</b> {report_clock()}"]
    return "\n".join(lines + report_footer(kind="stock"))


def radar_status_report(watching: int = 0) -> str:
    """Built on every send: a module-level constant froze its date at startup."""
    lines = ["📡 <b>الرادار يعمل | SAS PRO</b>", "", "⏳ لا توجد فرصة مؤكدة الآن"]
    if watching > 0:
        lines.append(f"👀 <b>تحت المراقبة:</b> {int(watching)} سهم")
    lines += [f"🕒 <b>آخر تحديث:</b> {report_clock()}", "",
              "🔔 ننشر الفرصة فور اكتمال شروطها"]
    return "\n".join(lines + report_footer(kind="stock"))


def daily_summary_report(rows, session_date) -> str:
    """Summarise recorded outcomes: symbol, entry, price, achieved, status."""
    reached = [r for r in rows if int(r.get("achieved") or 0) > 0]
    stopped = [r for r in rows if r not in reached and r.get("status") == "failed"]
    active = [r for r in rows if r not in reached and r.get("status") == "active"]
    other = len(rows) - len(reached) - len(stopped) - len(active)
    lines = ["📊 <b>ملخص اليوم | SAS PRO</b>", f"🗓 {_text(session_date)}", "",
             f"📌 <b>الفرص:</b> {len(rows)}",
             f"✅ <b>حققت هدفًا:</b> {len(reached)}",
             f"🛑 <b>ضربت الوقف:</b> {len(stopped)}",
             f"⏳ <b>مفتوحة:</b> {len(active)}"]
    if other:
        lines.append(f"➖ <b>بلا نتيجة متابعة:</b> {other}")
    ranked = sorted((r for r in rows if _number(r.get("entry")) and _number(r.get("price"))),
                    key=lambda r: _number(r["price"]) / _number(r["entry"]), reverse=True)
    if ranked:
        lines += ["", "<b>حسب آخر سعر مرصود</b>"]
        picks = [("🏆", "الأعلى", ranked[0])]
        if len(ranked) > 1:
            picks.append(("🔻", "الأدنى", ranked[-1]))
        for icon, label, r in picks:
            lines.append(f"{icon} <b>{label}:</b> <code>{_text(r['symbol'])}</code> | "
                         f"{return_text(r['price'], r['entry'])}")
    lines += ["", "⚠️ الأداء السابق لا يضمن النتائج القادمة"]
    return "\n".join(lines + report_footer(kind="stock")[1:])
