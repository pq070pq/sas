import asyncio
import logging
import json
import html
import math
import time
import httpx
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from .config import settings
from .db import SessionLocal, Subscription, RadarSignal, RadarOutcome, RadarRun, ScheduledReport, User
from .telegram import send_message, edit_message, bot_api
from .holiday_radar import publish_holiday_radar, publish_market_update
from .timeutil import utcnow, aware
from zoneinfo import ZoneInfo
from .market_calendar import market_status
from .market_brief import publish_market_brief
from .radar_learning import learn_radar_profile, get_radar_profile
from .shariah import check_shariah
from .maintenance import cleanup_old_data
from .quality_score import score_quality
from .quality_backtest import summarize_quality_outcomes
from .radar_lifecycle import is_current_active_opportunity, is_within_monitoring_window, is_fresh_quote_timestamp, has_post_signal_reverse_split
from sqlalchemy import func

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
logger.propagate = False

from .radar_policy import is_confirmed_opportunity
from .radar_targets import validate_bullish_plan
from .reporting import report_header, report_footer, stock_identity, riyadh_timestamp



async def _attach_reverse_split_data(tech: dict, symbol: str) -> dict:
    """Attach source-backed reverse-split facts to an outgoing stock report."""
    enriched = dict(tech or {})
    try:
        actions = await yahoo_corporate_actions(symbol)
        splits = actions.get("splits") or []
        reverse_splits = [
            event for event in splits
            if event.get("label_ar") == "تقسيم عكسي"
        ]
        latest = reverse_splits[0] if reverse_splits else None
        split_date = latest.get("date") if latest else None
        cycle_target_hit = None
        cycle_evidence = "لا توجد بيانات كافية للتحقق"
        if latest and split_date:
            try:
                # Inspect observed daily OHLCV since the split date. Historical
                # extremes are context only; only SAS target records can confirm
                # a consumed target without inventing a target level.
                from .panwatch import ohlcv as shared_ohlcv
                candles_result = await shared_ohlcv(
                    str(symbol).upper(), days=365, interval="1d",
                    min_candles=20, allow_twelve_data=True,
                )
                candles = candles_result.get("candles") or candles_result.get("data") or []
                post_split = []
                for candle in candles:
                    if not isinstance(candle, dict):
                        continue
                    stamp = candle.get("datetime") or candle.get("date") or candle.get("time") or candle.get("timestamp")
                    if isinstance(stamp, (int, float)):
                        try:
                            stamp = datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
                        except (ValueError, OSError, OverflowError):
                            continue
                    elif isinstance(stamp, str):
                        stamp = stamp[:10]
                    else:
                        continue
                    try:
                        if stamp >= split_date:
                            low = float(candle.get("low"))
                            high = float(candle.get("high"))
                            close = float(candle.get("close"))
                            if low > 0 and high >= low and close > 0:
                                post_split.append({"date": stamp, "low": low, "high": high, "close": close})
                    except (TypeError, ValueError):
                        continue
                if post_split:
                    post_low = min(post_split, key=lambda x: x["low"])
                    post_high = max(post_split, key=lambda x: x["high"])
                    latest_close = post_split[-1]["close"]
                    cycle_evidence = (
                        f"بيانات يومية بعد التقسيم: أدنى قاع مرصود ${post_low['low']:.4f} "
                        f"({post_low['date']})، وأعلى قمة ${post_high['high']:.4f} "
                        f"({post_high['date']})، وآخر إغلاق مرصود ${latest_close:.4f}. "
                        "هذه نطاقات سعرية تاريخية وليست إثباتًا وحدها لاكتمال هدف الدورة."
                    )
                else:
                    cycle_evidence = "لم تتوفر شموع يومية كافية بعد تاريخ التقسيم للتحقق من مسار السعر."
                async with SessionLocal() as db:
                    outcome = (await db.execute(
                        select(RadarOutcome)
                        .join(RadarSignal, RadarOutcome.radar_signal_id == RadarSignal.id)
                        .where(
                            RadarSignal.symbol == str(symbol).upper(),
                            RadarOutcome.session_date >= split_date,
                            RadarOutcome.achieved_target > 0,
                        )
                        .order_by(RadarOutcome.session_date.desc())
                        .limit(1)
                    )).scalars().first()
                if outcome is not None:
                    cycle_target_hit = True
                    cycle_evidence += (
                        f" وسجل SAS هدفًا محققًا بتاريخ {outcome.session_date} "
                        f"(الهدف رقم {outcome.achieved_target})."
                    )
                elif post_split:
                    cycle_evidence += " لم يُعثر على سجل SAS لهدف محقق بعد التقسيم؛ لا يمكن الجزم بأن الدورة مستهلكة أو جديدة."
            except Exception:
                logger.exception("Post-split cycle historical lookup failed for %s", symbol)
                cycle_evidence = "تعذر إكمال الفحص التاريخي؛ حالة الدورة غير محسومة."
        enriched["corporate_actions"] = {
            "source": actions.get("source") or "Yahoo Finance",
            "status": actions.get("status") or "unavailable",
            "reverse_split": bool(latest),
            "reverse_split_date": split_date,
            "reverse_split_ratio": latest.get("ratio") if latest else None,
            "verified": bool(latest and actions.get("status") == "ok"),
            "cycle_target_hit_after_split": cycle_target_hit,
            "cycle_evidence": cycle_evidence,
        }
    except Exception:
        logger.exception("Reverse-split lookup failed for %s", symbol)
        enriched["corporate_actions"] = {
            "source": "Yahoo Finance", "status": "unavailable",
            "reverse_split": False, "verified": False,
        }
    return enriched

def _money(value):
    try:
        return f"${float(value):,.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return "غير واضح"

async def expiry_cycle():
    now = utcnow()
    horizon = now + timedelta(hours=settings.expiry_warning_hours)
    async with SessionLocal() as db:
        subs = (await db.execute(select(Subscription).where(Subscription.active == True))).scalars().all()
        for sub in subs:
            expires_at = aware(sub.expires_at)
            user = (await db.execute(select(User).where(User.telegram_id == sub.telegram_id))).scalars().first()
            if user and user.free_access:
                continue
            if expires_at <= now:
                sub.active = False
                if user:
                    user.status = "expired"
                    user.subscription_expires = expires_at
                    user.updated_at = now
                try:
                    from .main import set_channel_access
                    await set_channel_access(sub.telegram_id, allow=False)
                except Exception:
                    pass
                try:
                    await send_message(sub.telegram_id,
                        "⛔ <b>انتهى اشتراك SAS PRO</b>\n\n"
                        f"📅 تاريخ الانتهاء: <b>{expires_at.strftime('%d/%m/%Y')}</b>\n\n"
                        "جدّد اشتراكك من Mini App للاستمرار."
                    )
                except Exception:
                    pass
            elif expires_at <= horizon and sub.warning_3d_sent_at is None:
                try:
                    await send_message(sub.telegram_id,
                        "⚠️ <b>تنبيه الاشتراك</b>\n\n"
                        "متبقي على اشتراكك <b>3 أيام أو أقل</b>.\n"
                        "بادر بالتجديد من صفحة التطبيق حتى يستمر وصولك بدون انقطاع.",
                        {"inline_keyboard": [[{"text": "📱 فتح صفحة الاشتراك", "web_app": {"url": settings.app_base_url}}]]} if settings.app_base_url else None
                    )
                    sub.warning_3d_sent_at = now
                    if user:
                        user.warning_sent_at = now
                        user.updated_at = now
                except Exception:
                    pass

        # تنبيه التجربة قبل انتهائها بثلاثة أيام، مرة واحدة فقط.
        trial_warning_users = (await db.execute(select(User).where(
            User.trial_expires.is_not(None),
            User.trial_expires > now,
            User.trial_expires <= horizon,
            User.status == "trial",
            User.warning_sent_at.is_(None),
        ))).scalars().all()
        for user in trial_warning_users:
            remaining_days = max(1, int((aware(user.trial_expires) - now).total_seconds() // 86400))
            try:
                await send_message(user.telegram_id,
                    "⚠️ <b>تنبيه قرب انتهاء التجربة المجانية</b>\n\n"
                    f"متبقي على تجربتك المجانية <b>{remaining_days} يوم</b>.\n"
                    "بادر بالاشتراك من صفحة التطبيق قبل انتهاء التجربة حتى لا يتوقف وصولك للقناة.\n\n"
                    "📱 افتح صفحة SAS PRO واختر الباقة المناسبة.",
                    {"inline_keyboard": [[{"text": "📱 فتح صفحة الاشتراك", "web_app": {"url": settings.app_base_url}}]]} if settings.app_base_url else None
                )
                user.warning_sent_at = now
                user.updated_at = now
            except Exception:
                pass

        # انتهاء التجربة: استبعاد المستخدم من قناة SAS PRO الرئيسية.
        trial_users = (await db.execute(select(User).where(User.trial_expires.is_not(None), User.trial_expires <= now, User.status == "trial"))).scalars().all()
        for user in trial_users:
            user.status = "expired"
            user.updated_at = now
            if settings.telegram_channel_id:
                try:
                    # Remove from channel without leaving a permanent ban.
                    from .main import set_channel_access
                    await set_channel_access(user.telegram_id, allow=False)
                except Exception:
                    logger.exception("Could not remove expired trial user %s from channel.", user.telegram_id)
            try:
                await send_message(user.telegram_id,
                    "⏳ <b>انتهت تجربتك المجانية في SAS PRO</b>\n\n"
                    "تم إيقاف وصولك للقناة. يمكنك اختيار إحدى الباقات المدفوعة من Mini App للاستمرار."
                )
            except Exception:
                pass
        await db.commit()


async def evaluate_radar_outcomes():
    """Evaluate only today's published radar signals with valid upward targets.

    Historical signals are never re-evaluated against today's price.
    """
    today_session = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    async with SessionLocal() as db:
        # Track today's newly published signals plus previously-created outcomes
        # that are still live. This lets a valid opportunity remain monitored
        # across session-date boundaries without resurrecting closed history.
        signals = (await db.execute(
            select(RadarSignal)
            .outerjoin(RadarOutcome, RadarOutcome.radar_signal_id == RadarSignal.id)
            .where(
                RadarSignal.telegram_message_id.is_not(None),
                (
                    (RadarSignal.session_date == today_session)
                    | (RadarOutcome.status.in_(("active", "target1", "target2", "target3", "target4")))
                ),
            )
            .order_by(RadarSignal.created_at.asc())
        )).scalars().unique().all()
        logger.info("Radar outcome evaluation: %d published signals (today + still-active history).", len(signals))

        for signal in signals:
            payload = json.loads(signal.payload or "{}")
            tech = payload.get("targets") or {}
            targets = []
            for value in (tech.get("targets") or [])[:5]:
                try:
                    level = float(value)
                    if level > 0:
                        targets.append(level)
                except (TypeError, ValueError):
                    continue

            # Only the live quote captured at publication is a valid entry.
            # Discovery/daily-close prices must never be substituted retrospectively.
            entry = payload.get("live_price")
            try:
                entry = float(entry) if entry is not None and math.isfinite(float(entry)) and float(entry) > 0 else None
            except (TypeError, ValueError, OverflowError):
                entry = None

            exit_level = tech.get("exit")
            try:
                exit_level = float(exit_level) if exit_level is not None else None
            except (TypeError, ValueError):
                exit_level = None

            existing = (await db.execute(
                select(RadarOutcome).where(RadarOutcome.radar_signal_id == signal.id)
            )).scalars().first()

            if existing is None:
                existing = RadarOutcome(
                    radar_signal_id=signal.id,
                    symbol=signal.symbol,
                    session_date=signal.session_date,
                    target1=targets[0] if len(targets) > 0 else None,
                    target2=targets[1] if len(targets) > 1 else None,
                    target3=targets[2] if len(targets) > 2 else None,
                    target4=targets[3] if len(targets) > 3 else None,
                    target5=targets[4] if len(targets) > 4 else None,
                    exit_level=exit_level,
                    entry_price=entry,
                    current_stop=exit_level,
                )
                db.add(existing)
                await db.flush()

            # Legacy signals without a captured publication-time live quote are
            # quarantined; an old discovery close is never a safe substitute.
            if entry is None:
                existing.status = "expired"
                payload["radar_active"] = False
                payload["strategy_status"] = "expired"
                payload["strategy_cancel_reason"] = "لا يتوفر سعر دخول حي ثابت وقت نشر الإشارة"
                signal.payload = json.dumps(payload, ensure_ascii=False)
                logger.warning(
                    "Radar outcome quarantined without immutable live entry: %s id=%s",
                    signal.symbol, signal.id,
                )
                continue
            if existing.entry_price is not None and not math.isclose(
                float(existing.entry_price), float(entry), rel_tol=1e-7, abs_tol=1e-7
            ):
                existing.status = "expired"
                payload["radar_active"] = False
                payload["strategy_status"] = "expired"
                payload["strategy_cancel_reason"] = "تعارض سعر الدخول المحفوظ مع سعر النشر الحي"
                signal.payload = json.dumps(payload, ensure_ascii=False)
                logger.error(
                    "Radar outcome entry mismatch rejected: %s id=%s stored=%s payload_live=%s",
                    signal.symbol, signal.id, existing.entry_price, entry,
                )
                continue

            # A verified reverse split changes the price scale. Never compare the
            # pre-split entry/stop/targets with post-split quotes or emit a false stop.
            if has_post_signal_reverse_split(signal.session_date, payload.get("corporate_actions")):
                if existing.status in ("active", "target1", "target2", "target3", "target4"):
                    existing.status = "expired"
                    payload["radar_active"] = False
                    payload["strategy_status"] = "expired"
                    payload["strategy_cancel_reason"] = "تغير مقياس السعر بسبب تقسيم عكسي موثق بعد إنشاء الإشارة"
                    signal.payload = json.dumps(payload, ensure_ascii=False)
                    logger.info("Radar outcome expired after verified reverse split: symbol=%s session_date=%s split_date=%s", signal.symbol, signal.session_date, (payload.get("corporate_actions") or {}).get("reverse_split_date"))
                continue

            # Never compare an old radar setup with today's quote: corporate actions,
            # stale entries and large price gaps can otherwise create false stop alerts.
            if not is_within_monitoring_window(signal.session_date, today_session, max_age_days=7):
                if existing.status in ("active", "target1", "target2", "target3", "target4"):
                    existing.status = "expired"
                    try:
                        signal_payload = json.loads(signal.payload or "{}")
                    except (TypeError, ValueError):
                        signal_payload = {}
                    signal_payload["radar_active"] = False
                    signal_payload["strategy_status"] = "expired"
                    signal_payload["strategy_cancel_reason"] = "انتهت مدة صلاحية الرصد دون تحقق موثوق"
                    signal.payload = json.dumps(signal_payload, ensure_ascii=False)
                    logger.info(
                        "Radar outcome expired as stale; no stop result emitted: symbol=%s session_date=%s",
                        signal.symbol, signal.session_date,
                    )
                continue

            if existing.entry_price is None and entry is not None:
                existing.entry_price = entry
            if existing.current_stop is None:
                existing.current_stop = existing.exit_level

            ordered_targets = [
                x for x in (
                    existing.target1, existing.target2,
                    existing.target3, existing.target4, existing.target5
                ) if x is not None
            ]

            # Reject malformed bullish targets: every target must be above entry
            # and targets must increase strictly. Invalid records can never alert.
            if existing.entry_price is None or existing.entry_price <= 0:
                existing.status = "expired"
                payload["radar_active"] = False
                payload["strategy_status"] = "expired"
                payload["strategy_cancel_reason"] = "سعر الدخول غير صالح ولا يمكن احتساب نتائج الصفقة"
                signal.payload = json.dumps(payload, ensure_ascii=False)
                logger.warning("Invalid radar outcome without entry: %s id=%s", signal.symbol, signal.id)
                continue
            plan = validate_bullish_plan(existing.entry_price, ordered_targets, existing.exit_level)
            if not plan["valid"]:
                existing.status = "expired"
                payload["radar_active"] = False
                payload["strategy_status"] = "expired"
                payload["strategy_cancel_reason"] = "مستويات الهدف أو الوقف غير صالحة مقابل سعر الدخول الحي"
                signal.payload = json.dumps(payload, ensure_ascii=False)
                logger.warning(
                    "Invalid radar targets rejected: %s id=%s reason=%s entry=%s targets=%s stop=%s",
                    signal.symbol, signal.id, plan["reason"], existing.entry_price,
                    ordered_targets, existing.exit_level,
                )
                continue
            ordered_targets = plan["targets"]

            if existing.status == "failed" or int(existing.achieved_target or 0) >= len(ordered_targets):
                continue

            try:
                from .market import quote
                q = await quote(signal.symbol)
                quote_source = str(q.get("source") or "").strip()
                if q.get("is_delayed") or quote_source.casefold() == "cusp wealth":
                    logger.info(
                        "Radar target evaluation skipped delayed quote: symbol=%s source=%s",
                        signal.symbol, quote_source or "unknown",
                    )
                    continue
                price = q.get("price")
                if price is None:
                    continue
                price = float(price)
                existing.current_price = price
                existing.evaluated_at = utcnow()

                # Alert once per evaluation, for the highest newly reached target only.
                # This avoids flooding the channel if a quote jumps across several levels.
                last_alert = int(existing.last_alert_target or 0)
                reached = [
                    (idx, float(target))
                    for idx, target in enumerate(ordered_targets, start=1)
                    if idx > last_alert and price >= float(target)
                ]
                newly_reached = []
                if reached:
                    idx, target = reached[-1]
                    existing.achieved_target = idx
                    existing.last_alert_target = idx
                    existing.status = f"target{idx}"
                    new_stop = existing.entry_price if idx == 1 else ordered_targets[idx - 2]
                    if existing.current_stop is None or new_stop > existing.current_stop:
                        existing.current_stop = new_stop
                    newly_reached.append((idx, target))

                if newly_reached:
                    from .main import build_report
                    updated_report = build_report(
                        signal.symbol,
                        {"price": price, "change_pct": payload.get("change_pct"), "source": q.get("source")},
                        tech,
                        payload.get("classification") or {},
                        existing,
                    )
                    try:
                        await edit_message(settings.telegram_channel_id, int(signal.telegram_message_id), updated_report)
                    except Exception:
                        logger.exception("Radar parent message edit failed: %s", signal.symbol)

                    # Send exactly one notification for the highest newly crossed target.
                    idx, target = newly_reached[0]
                    profit_text = ""
                    if existing.entry_price and existing.entry_price > 0:
                        profit = ((price / existing.entry_price) - 1.0) * 100.0
                        profit_text = f"\n📈 العائد من دخول الرصد: <b>{profit:+.2f}%</b>"
                    stop_text = (
                        f"\n🛡 الوقف الجديد: <b>{_money(existing.current_stop)}</b>"
                        if existing.current_stop is not None else ""
                    )
                    final = idx == len(ordered_targets)
                    title = "📢 <b>تنبيه أهداف ✅</b>\n\n🏆 تحقق آخر هدف" if final else f"📢 <b>تنبيه أهداف ✅</b>\n\n🎯 تحقق الهدف {idx}"
                    next_target = ordered_targets[idx] if idx < len(ordered_targets) else None
                    next_text = (
                        f"\n🎯 الهدف التالي: <b>{_money(next_target)}</b>"
                        if next_target is not None else "\n🏆 اكتملت جميع الأهداف المسجلة."
                    )
                    quote_source = str(q.get("source") or "").strip()
                    source_text = ""  # Provider names are internal diagnostics, not user-facing report content.
                    checked_at = utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
                    target_lines = report_header(
                        "تحديث نتيجة فرصة الرادار",
                        subtitle=f"{signal.symbol} • {'تحقق آخر هدف' if final else f'تحقق الهدف {idx}'}",
                        as_of=riyadh_timestamp(),
                    )
                    target_lines += stock_identity(
                        signal.symbol,
                        strategy=str(payload.get("momentum_section") or payload.get("radar_type") or "الرادار الموحد"),
                        status="تم تحقق هدف فعلي",
                        price=price,
                        change=payload.get("change_pct"),
                        source=str(q.get("source") or "") or None,
                        updated_at=str(q.get("datetime") or "") or None,
                    )
                    target_lines += [
                        f"🎯 <b>الهدف المحقق:</b> {_money(target)}",
                        f"📈 <b>العائد من دخول الرصد:</b> {((price / existing.entry_price) - 1.0) * 100.0:+.2f}%" if existing.entry_price and existing.entry_price > 0 else "📈 العائد: غير محسوب",
                        f"🛡 <b>الوقف المحدّث:</b> {_money(existing.current_stop)}" if existing.current_stop is not None else "🛡 الوقف المحدّث: غير متوفر",
                        f"🎯 <b>الهدف التالي:</b> {_money(next_target)}" if next_target is not None else "🏆 اكتملت جميع الأهداف المسجلة.",
                        "📌 حالة الرصد: مستمر إذا استمر الزخم" if next_target is not None else "📌 حالة الرصد: اكتملت الأهداف المسجلة",
                    ]
                    target_lines += report_footer(kind="stock")
                    await send_message(
                        settings.telegram_channel_id,
                        "\\n".join(target_lines),
                        reply_to_message_id=int(signal.telegram_message_id),
                    )

                stop_triggered = (
                    existing.current_stop is not None
                    and price <= float(existing.current_stop)
                    and existing.achieved_target < len(ordered_targets)
                )
                if stop_triggered:
                    existing.status = "failed"
                    try:
                        signal_payload = json.loads(signal.payload or "{}")
                    except (TypeError, ValueError):
                        signal_payload = {}
                    signal_payload["radar_active"] = False
                    signal_payload["strategy_status"] = "cancelled"
                    signal_payload["strategy_cancel_reason"] = "لم يتحقق الهدف وتم تفعيل الوقف"
                    signal.payload = json.dumps(signal_payload, ensure_ascii=False)
                    from .main import build_report
                    updated_report = build_report(
                        signal.symbol,
                        {"price": price, "change_pct": payload.get("change_pct")},
                        tech,
                        payload.get("classification") or {},
                        existing,
                    )
                    try:
                        await edit_message(settings.telegram_channel_id, int(signal.telegram_message_id), updated_report)
                    except Exception:
                        logger.exception("Radar parent message stop edit failed: %s", signal.symbol)

                    stop_lines = report_header(
                        "إغلاق فرصة الرادار",
                        subtitle=f"{signal.symbol} • تم تفعيل الوقف",
                        as_of=riyadh_timestamp(),
                    )
                    stop_lines += stock_identity(
                        signal.symbol,
                        strategy=str(payload.get("momentum_section") or payload.get("radar_type") or "الرادار الموحد"),
                        status="انتهت الفرصة عند الوقف",
                        price=price,
                        source=str(q.get("source") or "") or None,
                        updated_at=str(q.get("datetime") or "") or None,
                    )
                    stop_lines += [
                        f"🛡 <b>الوقف المفعّل:</b> {_money(existing.current_stop)}",
                        f"🎯 <b>الأهداف المحققة:</b> {existing.achieved_target}",
                        "🚫 <b>حالة الاستراتيجية:</b> ملغية",
                        "📌 تم إنهاء المتابعة بعد رصد تفعيل الوقف فعليًا.",
                    ]
                    stop_lines += report_footer(kind="stock")
                    await send_message(
                        settings.telegram_channel_id,
                        "\\n".join(stop_lines),
                        reply_to_message_id=int(signal.telegram_message_id),
                    )

            except Exception as exc:
                if "429" in str(exc) or "Too Many Requests" in str(exc):
                    logger.warning("Radar outcome quote throttled for %s; skipping this evaluation cycle.", signal.symbol)
                else:
                    logger.exception("Radar outcome evaluation failed: %s", signal.symbol)
                continue

        await db.commit()


_radar_open_announced = False
_radar_no_opportunity_announced = False
_radar_no_opportunity_last_sent = 0.0
_radar_seen = set()

RADAR_STATUS = "\\n".join(
    report_header(
        "حالة الرادار الموحد",
        subtitle="الرصد مستمر • لا تظهر الفرصة إلا بعد اجتياز شروطها",
        as_of=riyadh_timestamp(),
    )
    + [
        "🛰️ نتابع الأسهم الأمريكية ونراجع الحركة والسيولة والتأكيد الفني.",
        "⏳ لا توجد فرصة مؤكدة حاليًا.",
        "📨 عند ظهور فرصة مستوفية للشروط، سيظهر تقريرها ضمن القناة.",
        "⚠️ الأسهم المضاربية عالية المخاطر وقد تتغير أسعارها بسرعة.",
    ]
    + report_footer(kind="stock")
)


def _compact_radar_report(symbol, quote_data, tech, classification, row):
    """Build a concise stock alert using only fields supplied by data providers."""
    quote_data = quote_data if isinstance(quote_data, dict) else {}
    tech = tech if isinstance(tech, dict) else {}
    row = row if isinstance(row, dict) else {}
    classification = classification if isinstance(classification, dict) else {}
    fundamentals = tech.get("fundamentals") if isinstance(tech.get("fundamentals"), dict) else {}
    news = tech.get("news_items") if isinstance(tech.get("news_items"), list) else row.get("news_items") or []

    def find_value(keys, sources):
        for source in sources:
            if isinstance(source, dict):
                for key in keys:
                    value = source.get(key)
                    if value not in (None, "", "—", "N/A"):
                        return value
        return None

    def fmt_number(value, decimals=0):
        try:
            number = float(value)
            if not math.isfinite(number):
                return "غير متاح"
            return f"{number:,.{decimals}f}"
        except (TypeError, ValueError):
            return "غير متاح"

    price = quote_data.get("price") or row.get("live_price") or row.get("price")
    change = quote_data.get("change_pct")
    if change is None:
        change = row.get("live_change_pct", row.get("change_pct"))
    volume = find_value(("volume", "total_volume", "day_volume"), (quote_data, row, tech))
    float_shares = find_value(("float_shares", "float", "shares_float", "public_float"), (fundamentals, tech, row))
    rvol = find_value(("momentum_rvol_10d", "relative_volume", "rvol"), (row, classification, tech))
    ctb = find_value(("ctb", "cost_to_borrow", "cost_to_borrow_pct", "borrow_fee", "short_borrow_rate"), (fundamentals, tech, row))
    filing = find_value(("filing", "latest_filing", "filing_type", "sec_filing", "filing_status"), (fundamentals, tech, row))
    section = str(row.get("momentum_section") or classification.get("momentum_section") or "").lower()
    move_type = {
        "accumulation": "تجميع مبكر",
        "movement": "زخم صاعد",
        "breakout": "اختراق قريب",
    }.get(section, "زخم صاعد" if isinstance(change, (int, float)) and change > 0 else "حركة مرصودة")
    filing_text = str(filing) if filing is not None else (
        "يوجد خبر/إفصاح" if any(
            "filing" in str(item).lower() or "إفصاح" in str(item)
            for item in news if isinstance(item, dict)
        ) else None
    )
    ctb_text = fmt_number(ctb, 2) + "%" if ctb is not None else None
    if isinstance(ctb, str):
        ctb_text = html.escape(ctb)
    float_text = html.escape(float_shares) if isinstance(float_shares, str) else fmt_number(float_shares)
    radar_kind = str(
        row.get("radar_type")
        or classification.get("radar_type")
        or row.get("momentum_section")
        or classification.get("momentum_section")
        or ""
    ).lower()
    radar_kind_labels = {
        "accumulation": "تجميع مبكر",
        "movement": "مضاربي لحظي — حركة مؤكدة",
        "breakout": "اختراق فني",
        "early_mover": "مرشح مبكر — متابعة داخلية",
        "analyst_target": "رادار أهداف المحللين",
        "intraday_speculative": "سهم مضاربي 🚀",
    }
    radar_kind_label = radar_kind_labels.get(radar_kind, move_type)
    is_finviz_speculative = bool(row.get("finviz_speculative") or row.get("radar_type") == "intraday_speculative")
    report_title = "فرصة رادار موحد"
    report_status = "فرصة مؤكدة" if classification.get("opportunity_status") == "confirmed" else "مرشح تحت المراقبة"
    lines = report_header(
        report_title,
        subtitle="تقرير فرصة سهم • " + radar_kind_label,
        as_of=str(quote_data.get("datetime") or "") or None,
        session=str(row.get("session") or "") or None,
    )
    lines += stock_identity(
        symbol,
        strategy=radar_kind_label,
        status=report_status,
        price=price,
        change=change,
        source=str(quote_data.get("source") or row.get("live_price_source") or "") or None,
        updated_at=str(quote_data.get("datetime") or "") or None,
    )
    lines.append("📈 <b>نوع الحركة:</b> " + html.escape(move_type))
    if is_finviz_speculative:
        lines.append("🧲 <b>فلتر المضاربة:</b> متوسط حجم &gt; 500K | Float &lt; 20M | RVOL &gt; 2 | ارتفاع ≥ 5%")
        lines.append("ℹ️ <b>مصدر الاكتشاف:</b> Finviz؛ السعر الحي والتأكيد النهائي من SAS PRO")
    # Price/change/source are rendered once in the shared stock identity block.
    if float_shares is not None:
        lines.append(f"📦 <b>الأسهم المتاحة (Float):</b> {float_text}")
    if rvol is not None:
        lines.append(f"📉 <b>الحجم النسبي (RVOL):</b> {fmt_number(rvol, 2)} مرة")
    if volume is not None:
        lines.append(f"📊 <b>الحجم الكلي:</b> {fmt_number(volume)} سهم")
    if ctb_text is not None:
        lines.append(f"💰 <b>تكلفة الاقتراض (CTB):</b> {ctb_text}")
    if filing_text:
        lines.append(f"🗂️ <b>الإفصاح التنظيمي:</b> {html.escape(filing_text)}")
    enrichment = tech.get("report_enrichment") if isinstance(tech.get("report_enrichment"), dict) else {}
    float_source = enrichment.get("float_source")
    ctb_source = enrichment.get("ctb_source")
    filing_source = enrichment.get("filing_source")
    filing_url = tech.get("filing_url") or enrichment.get("filing_url")
    if float_shares is not None and float_source:
        lines.append(f"🔎 <b>مصدر Float:</b> {html.escape(str(float_source))}")
    if ctb is not None and ctb_source:
        lines.append(f"🔎 <b>مصدر CTB:</b> {html.escape(str(ctb_source))}")
    if filing_source:
        if filing_url:
            lines.append(f'🔎 <b>مصدر الإفصاح:</b> <a href="{html.escape(str(filing_url), quote=True)}">{html.escape(str(filing_source))}</a>')
        else:
            lines.append(f"🔎 <b>مصدر الإفصاح:</b> {html.escape(str(filing_source))}")
    sec_data = tech.get("sec_edgar") if isinstance(tech.get("sec_edgar"), dict) else {}
    sec_filings = sec_data.get("filings") if isinstance(sec_data.get("filings"), list) else []
    sec_lines = []
    for item in sec_filings[:3]:
        if not isinstance(item, dict):
            continue
        form = str(item.get("form") or "").strip()
        filed = str(item.get("filed") or "").strip()
        url = str(item.get("url") or "").strip()
        if not form or not filed:
            continue
        label = html.escape(form + " · " + filed)
        if url.startswith("https://www.sec.gov/"):
            sec_lines.append(f'• <a href="{html.escape(url, quote=True)}">{label}</a>')
        else:
            sec_lines.append("• " + label)
    if sec_lines:
        lines.append("🏛️ <b>إفصاحات SEC الرسمية (للاطلاع):</b>\n" + "\n".join(sec_lines))
    actions = tech.get("corporate_actions") if isinstance(tech.get("corporate_actions"), dict) else {}
    if actions.get("reverse_split") is True:
        lines += [
            "",
            "⚠️ <b>نوع السهم ومخاطر التقسيم العكسي</b>",
            "🏷️ <b>التصنيف:</b> سهم لديه تقسيم عكسي مسجل — قد يكون عائدًا من تقسيم.",
        ]
        split_date = actions.get("reverse_split_date")
        split_ratio = actions.get("reverse_split_ratio")
        if split_date:
            lines.append("📅 <b>تاريخ التقسيم:</b> " + html.escape(str(split_date)))
        if split_ratio:
            lines.append("🔀 <b>نسبة التقسيم:</b> " + html.escape(str(split_ratio)))
        lines += [
            "🔴 <b>مستوى المخاطر: مرتفع</b> — التقسيم العكسي لا يضيف قيمة اقتصادية للشركة بحد ذاته.",
            "• مخاطر استمرار الهبوط والتذبذب العالي وضعف السيولة وفروقات الأسعار.",
            "• راجع الإصدارات الجديدة والتمويل والضمانات ومتطلبات الإدراج.",
            (
                "⛔ <b>دورة الرادار:</b> سُجل هدف محقق بعد التقسيم؛ لا تُصنّف تلقائيًا كدورة جديدة."
                if actions.get("cycle_target_hit_after_split") is True
                else "🟠 <b>دورة الرادار:</b> " + html.escape(str(actions.get("cycle_evidence") or "لم يتم التحقق من دورة ما بعد التقسيم."))
            ),
            "📚 <b>مصدر الحدث:</b> Yahoo Finance — تحقق من إفصاح الشركة قبل اتخاذ القرار.",
        ]
    lines += report_footer(kind="stock")
    return "\n".join(lines)


def _radar_criteria_explanation(row, quote_data, gate_passed, gate_reason):
    """Explain observed radar checks without treating missing data as a pass."""
    row = row if isinstance(row, dict) else {}
    checks = row.get("radar_checks") if isinstance(row.get("radar_checks"), dict) else {}
    cls = row.get("classification") if isinstance(row.get("classification"), dict) else {}
    quote_data = quote_data if isinstance(quote_data, dict) else {}
    passed, failed, unknown = [], [], []
    labels = [
        ("momentum", "فلتر الزخم الأساسي"), ("sas_core", "شروط SAS Core"),
        ("liquidity", "فلتر السيولة"), ("rvol", "الحجم النسبي RVOL ≥ 1.0×"),
        ("target", "وجود هدف فني مؤكد"), ("live_levels", "توفر مستويات فنية"),
        ("no_distribution", "عدم رصد خطر تصريف"), ("no_bearish_hs", "عدم رصد نموذج هابط"),
        ("no_chase", "عدم رصد خطر مطاردة السعر"), ("advanced_confirmation", "التأكيد الفني المتقدم")
    ]
    for key, label in labels:
        value = checks.get(key)
        if key == "sas_core" and key not in checks:
            value = cls.get("pass") if "pass" in cls else None
        if key == "advanced_confirmation" and key not in checks:
            value = cls.get("advanced_confirmation_pass") if "advanced_confirmation_pass" in cls else None
        (passed if value is True else failed if value is False else unknown).append(label)
    price = quote_data.get("price") or row.get("live_price") or row.get("price")
    change = quote_data.get("change_pct")
    if change is None:
        change = row.get("live_change_pct", row.get("change_pct"))
    rvol, threshold = checks.get("momentum_rvol"), checks.get("momentum_rvol_threshold")
    quality = row.get("quality_score") if isinstance(row.get("quality_score"), dict) else {}
    score, rr = cls.get("score"), checks.get("risk_reward")
    lines = [
        "", "━━━━━━━━━━━━━━━━━━", "🧾 <b>لماذا أرسل SAS PRO هذا السهم؟</b>",
        "• اكتشفه محرك الرادار وأدخله نتائج الفحص؛ النشر يشرح الحالة ولا يعني أن الصفقة مؤكدة.",
        "", "✅ <b>الشروط التي تحققت</b>"
    ]
    lines += ["• " + html.escape(x) for x in passed] or ["• لا توجد شروط اجتياز مستقلة موثقة."]
    lines += ["", "❌ <b>الشروط التي لم تتحقق</b>"]
    lines += ["• " + html.escape(x) for x in failed] or ["• لا يوجد فشل مسجل في هذه المجموعة."]
    lines += ["", "➖ <b>غير محسوم / بيانات غير متاحة</b>"]
    lines += ["• " + html.escape(x) for x in unknown] or ["• لا توجد شروط غير محسومة في القائمة."]
    lines += [
        "", "📊 <b>البيانات التي استند إليها التقرير</b>",
        "• السعر: <b>" + (html.escape("$%.4f" % float(price)) if isinstance(price, (int, float)) and float(price) > 0 else "غير متوفر") + "</b>",
        "• التغير: <b>" + (html.escape("%+.2f%%" % float(change)) if isinstance(change, (int, float)) else "غير متوفر") + "</b>",
        "• RVOL: <b>" + (html.escape("%.2f×" % float(rvol)) if isinstance(rvol, (int, float)) else "غير متوفر") + "</b>" + (" — العتبة: " + html.escape("%.2f×" % float(threshold)) if isinstance(threshold, (int, float)) else ""),
        "• SAS Core: <b>" + (html.escape(str(score)) + "/100" if isinstance(score, (int, float)) else "غير متوفر") + "</b>",
        "• جودة الفرصة: <b>" + (html.escape(str(quality.get("score"))) + "/100" if isinstance(quality.get("score"), (int, float)) else "غير متوفر") + "</b>",
        "• Risk/Reward: <b>" + (html.escape("%.2f" % float(rr)) if isinstance(rr, (int, float)) else "غير متوفر") + "</b>",
        "", "📣 <b>قرار الإرسال للقناة</b>",
        "• السبب: رُصد السهم ضمن نتائج محرك SAS PRO؛ لذلك أُرسل التقرير لإظهار الشروط المتحققة وغير المتحققة.",
        "• بوابة التأكيد: <b>" + ("اجتازها" if gate_passed else "لم يجتزها") + "</b>",
        "• سبب البوابة: " + html.escape(str(gate_reason or "غير مسجل")),
        "• حالة الفرصة: <b>" + html.escape(str(cls.get("opportunity_status") or "غير محددة")) + "</b>",
        "• جاهزية التأكيد: <b>" + ("نعم" if cls.get("confirmation_ready") else "لا") + "</b>",
        "⚠️ الرصد ليس توصية شراء أو بيع ولا ضمانًا للنتيجة."
    ]
    return "\n".join(lines)


def _radar_channel_gate(status, row, quote_data, learning=None):
    """Final Telegram gate: broad scanner finds candidates, this gate decides what reaches the channel.
    
    Extended-hours prices can move on thin liquidity, so a price jump alone is never
    enough. We keep scanning broadly (so opportunities remain visible to the app/logs),
    but Telegram only receives an extended-hours signal after live-price, liquidity,
    momentum and independent technical confirmation agree.
    """
    session = str((status or {}).get("session") or "")
    extended = session in {"premarket", "afterhours", "night"}
    overnight = session == "night"

    classification = row.get("classification") or {}
    # لا تسمح بوابة القناة أو التطبيق بفرصة "مراقبة" غير مكتملة.
    # يجب أن يعلن scanner.py صراحةً أن الهدف/الوقف/R:R مكتملة.
    if classification.get("opportunity_status") != "confirmed" or not bool(classification.get("confirmation_ready")):
        return False, "الفرصة ما زالت تحت المراقبة ولم تكتمل شروط التأكيد"
    targets = row.get("targets") or {}
    # Publication decisions must use the provider quote itself. Never fall back
    # to the scanner's daily-close/discovery snapshot when the live quote is zero/missing.
    price = None
    try:
        quote_value = (quote_data or {}).get("price")
        price = float(quote_value) if quote_value is not None else 0.0
    except (TypeError, ValueError, OverflowError):
        price = 0.0

    change = (quote_data or {}).get("change_pct")
    if change is None:
        change = row.get("live_change_pct")
    if change is None:
        change = row.get("change_pct")
    try:
        change = float(change or 0)
    except (TypeError, ValueError):
        change = 0.0

    try:
        # Prefer observed session volume from a fresh 1-minute extended-hours
        # quote; fall back to the scanner's session volume field only when the
        # quote provider does not expose it.
        volume = float((quote_data or {}).get("session_volume") or row.get("volume") or 0)
    except (TypeError, ValueError):
        volume = 0.0
    dollar_volume = price * volume

    # Universal anti-fake safeguards: channel messages must be backed by
    # an actual live quote. Never substitute a discovery snapshot or historical
    # Stooq close when the US market is actively being scanned.
    quote_source = str((quote_data or {}).get("source") or "").strip().lower()
    quote_price = (quote_data or {}).get("price")
    if not math.isfinite(price) or price <= 0 or not math.isfinite(volume) or volume <= 0 or quote_price is None:
        return False, "بيانات السعر/الحجم الحي غير متاحة"
    if bool((quote_data or {}).get("stale")):
        return False, "السعر موسوم كبيانات قديمة"
    quote_time = (quote_data or {}).get("datetime")
    max_quote_age = 900 if extended else 300
    if not is_fresh_quote_timestamp(quote_time, max_age_seconds=max_quote_age):
        return False, "وقت تحديث السعر غير متاح أو تجاوز حد الحداثة المسموح"
    raw_targets = targets.get("targets") if isinstance(targets, dict) else None
    if raw_targets:
        stop_candidate = targets.get("exit") or targets.get("stop") or targets.get("stop_loss")
        plan = validate_bullish_plan(price, raw_targets, stop_candidate)
        if not plan["valid"]:
            return False, f"مستويات الهدف/الوقف غير صالحة مقابل السعر الحي: {plan['reason']}"
    if not extended and (
        "stooq" in quote_source
        or "last close" in quote_source
        or "snapshot" in quote_source
        or quote_source in {"", "unavailable"}
    ):
        return False, "لا يوجد سعر لحظي موثوق للجلسة الحالية"
    if classification.get("distribution_risk") or classification.get("bearish_head_shoulders"):
        return False, "تناقض هابط قوي"

    # A confirmed, shallow breakout retest is not automatically a chase just
    # because price remains far above EMA20. Permit this narrow exception only
    # when the scanner has already confirmed the opportunity, the retest is
    # valid, extension is measurable and <= 8%, structure is bullish, and no
    # fake-breakout/bearish-distribution warning exists. All live-quote,
    # stop, session and extended-hours gates below still apply.
    try:
        breakout_extension = float(classification.get("breakout_extension_pct"))
    except (TypeError, ValueError):
        breakout_extension = None
    valid_retest_entry = bool(
        classification.get("breakout_retest")
        and not classification.get("breakout_fake")
        and bool(classification.get("market_structure_bullish"))
        and breakout_extension is not None
        and 0 <= breakout_extension <= 8.0
        and float(classification.get("rsi14") or 0) <= 73
    )
    if classification.get("chase_risk") and not valid_retest_entry:
        return False, "مطاردة سعرية"
    # لا نكرر قرار الرادار هنا. scanner.py هو صاحب قرار صلاحية الفرصة.
    # بوابة القناة تتحقق فقط من سلامة بيانات النشر ومخاطر الإرسال، حتى لا
    # تظهر الفرصة في الرادار ثم تختفي بسبب فلتر ثانٍ مختلف.
    # محرك الرادار هو صاحب قرار اكتشاف الفرصة. لا نعيد هنا تطبيق مرشح RVOL
    # والحركة للمرة الثانية، لأن ذلك كان يجعل السهم يظهر في نتائج الرادار ثم
    # يختفي قبل القناة. هذه البوابة مسؤولة عن سلامة النشر فقط:
    # سعر لحظي حقيقي + بيانات حجم + عدم وجود تناقض هابط/مطاردة + وقف منطقي.
    # قوة الفرصة وترتيب أفضل 5 تأتي من scanner.py.
    rvol_gate = float(classification.get("rvol") or 0)
    intraday_confirmation = bool(classification.get("intraday_confirmation"))
    breakout_confirmed = bool(classification.get("breakout_confirmed"))
    accumulation = bool(classification.get("accumulation"))
    fib_zone = bool((classification.get("fibonacci") or {}).get("zone"))

    # A target is optional. If no real resistance is available, publish the
    # opportunity without a fabricated target; the report must say that no
    # confirmed target exists rather than inventing one.

    # Prevent misleading R:R created by an unrealistically tight stop.
    # The stop must leave a minimum 0.75% breathing room from the live entry.
    try:
        stop_level = float(targets.get("exit") or targets.get("stop") or 0)
    except (TypeError, ValueError):
        stop_level = 0
    if not math.isfinite(stop_level) or stop_level <= 0 or stop_level >= price:
        return False, "مستوى الوقف غير صالح مقابل سعر الدخول الحي"
    stop_distance_pct = ((price - stop_level) / price) * 100
    if stop_distance_pct < 0.75:
        return False, "وقف ضيق بشكل غير واقعي"

    if not extended:
        # لا نضع حدًا ثانيًا للحركة أو RVOL هنا. إذا وصل السهم إلى هذه
        # المرحلة فهو مرشح من محرك SAS، ونحتاج فقط إلى بيانات لحظية حقيقية
        # حتى لا يتحول فشل مزود الاقتباس إلى إشارة وهمية.
        if price > 0 and volume > 0:
            return True, "جلسة رئيسية — مرشح SAS مؤكد ببيانات لحظية"
        return False, "بيانات السعر/الحجم الحي غير متاحة"

    # Overnight ATS is a separate venue/session from pre-market and after-hours.
    # Generic prepost/extended_price fields do not prove a quote is from the
    # active overnight session. Keep candidates watch-only until a provider
    # explicitly identifies a live overnight quote.
    if overnight and not bool((quote_data or {}).get("is_overnight_hours")):
        return False, "لا يوجد سعر موثق لجلسة التداول الليلي نفسها"
    # Extended-hours channel messages require an explicitly extended quote.
    if not bool((quote_data or {}).get("is_extended_hours")):
        return False, "السعر الحالي غير موثق كبيانات ممتدة"

    # Extended hours: reject price-only spikes. Nasdaq/SEC note that these
    # sessions generally have lower liquidity and higher volatility.
    if change < 1.0:
        return False, "حركة ممتدة ضعيفة"
    # بعد الإغلاق نرصد الحركة الحقيقية حتى لو كانت السيولة أقل من جلسة التداول
    # الرئيسية، لكن لا نسمح بارتفاع سعري وحيد دون تأكيد.
    if dollar_volume < 500_000:
        return False, "سيولة ممتدة غير كافية"

    rvol = float(classification.get("rvol") or 0)
    intraday_confirmation = bool(classification.get("intraday_confirmation"))
    breakout_confirmed = bool(classification.get("breakout_confirmed"))
    advanced_confirmation = bool(classification.get("advanced_confirmation_pass"))
    catalyst = bool(row.get("catalyst") or row.get("news_count"))

    independent_confirmation = (
        intraday_confirmation
        or (breakout_confirmed and rvol >= 1.5)
        or (advanced_confirmation and rvol >= 1.5)
        or (catalyst and rvol >= 2.0 and change >= 5.0)
    )
    if not independent_confirmation:
        return False, "ارتفاع سعري بلا تأكيد حجم/بنية مستقل"

    return True, "تأكيد ممتد: سعر + سيولة + حجم + بنية/خبر"


async def _notify_radar_admin_once(report_key: str, message: str):
    """Send one operational radar alert to the configured owner per session/reason."""
    owner_id = int(settings.owner_telegram_id or 0)
    if not owner_id or not settings.telegram_bot_token:
        logger.warning("RADAR_ADMIN_ALERT_SKIPPED key=%s reason=owner_or_bot_not_configured", report_key)
        return False
    async with SessionLocal() as db:
        exists = (await db.execute(
            select(ScheduledReport).where(ScheduledReport.report_key == report_key[:64])
        )).scalars().first()
        if exists:
            return False
        await send_message(owner_id, message)
        db.add(ScheduledReport(report_key=report_key[:64]))
        await db.commit()
    logger.warning("RADAR_ADMIN_ALERT_SENT key=%s owner_id=%s", report_key, owner_id)
    return True


async def stock_radar_cycle():
    global _radar_open_announced, _radar_no_opportunity_announced, _radar_no_opportunity_last_sent
    cycle_started = utcnow()
    # Initialize at cycle entry so exception/early paths cannot reference it before assignment.
    daily_app_symbols = set()
    status = market_status()
    session_date = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    run = RadarRun(
        session_date=session_date,
        session=str(status.get("session") or "unknown"),
        started_at=cycle_started,
        status="running",
    )
    async with SessionLocal() as db:
        db.add(run)
        await db.commit()
        await db.refresh(run)
    logger.info("RADAR_CYCLE_STARTED id=%s session=%s session_date=%s", run.id, status.get("session"), session_date)

    async def finish_cycle(final_status, diagnostics=None, *, gate_passed=0, sent=0, app_only=0, gate_rejections=None, top_opportunities=None, error=None):
        finished = utcnow()
        run.status = final_status
        run.finished_at = finished
        run.duration_seconds = round((finished - cycle_started).total_seconds(), 2)
        diagnostics = diagnostics or {}
        run.candidates = int(diagnostics.get("candidates") or 0)
        run.shortlist = int(diagnostics.get("shortlist") or 0)
        run.passed = int(diagnostics.get("passed") or 0)
        run.filtered = int(diagnostics.get("filtered") or 0)
        run.errors = int(diagnostics.get("errors") or 0)
        run.channel_gate_passed = int(gate_passed or 0)
        run.channel_sent = int(sent or 0)
        run.channel_app_only = int(app_only or 0)
        run.channel_gate_rejections = json.dumps(gate_rejections or {}, ensure_ascii=False)
        run.top_opportunities = json.dumps(top_opportunities or [], ensure_ascii=False)
        run.diagnostics = json.dumps(diagnostics, ensure_ascii=False)
        if error:
            run.error_type = type(error).__name__
            run.error_message = str(error)[:4000]
        async with SessionLocal() as db:
            db.add(run)
            await db.commit()
        logger.info(
            "RADAR_CYCLE_FINISHED id=%s status=%s duration=%.1fs candidates=%d shortlist=%d passed=%d filtered=%d errors=%d gate_passed=%d sent=%d app_only=%d",
            run.id, final_status, run.duration_seconds or 0, run.candidates, run.shortlist,
            run.passed, run.filtered, run.errors, run.channel_gate_passed,
            run.channel_sent, run.channel_app_only,
        )

    if not settings.telegram_channel_id or not settings.telegram_bot_token:
        await finish_cycle("skipped", {"status": "telegram_not_configured"})
        logger.warning("Stock radar skipped: Telegram channel/token is not configured.")
        return

    try:
        learning_profile = await get_radar_profile()
    except Exception:
        learning_profile = {"rvol_floor": 0.50, "change_floor": 0.0, "samples": 0}

    # الرادار يعمل فقط داخل جلسات الرصد الفعلية: البري ماركت، الرئيسية،
    # بعد الإغلاق، والليل بعد إطلاق جلسة Nasdaq الجديدة.
    # الفترة السابقة للبري ماركت ليست جلسة رصد؛ ننتظر 04:00 ET.
    if status["holiday"] or status["session"] in {"weekend", "overnight", "night_pending"}:
        _radar_open_announced = False
        _radar_no_opportunity_announced = False
        await finish_cycle("skipped", {"status": "market_closed", "session": status.get("session"), "holiday": bool(status.get("holiday"))})
        logger.info("Stock radar skipped: market holiday/weekend (session=%s).", status.get("session"))
        return

    # لا نرسل رسالة "لا توجد فرصة" قبل انتهاء الفحص؛ القرار يعتمد على
    # بوابة القناة الفعلية، وليس على مجرد بدء الدورة.

    try:
        from .scanner import scan_us_low_price_stocks
        from .main import build_report
        from .market import quote
        from .news import company_fundamentals
        from .ai_radar import analyze_stock

        scan_result = await scan_us_low_price_stocks()
        diagnostics = scan_result.get("diagnostics") or {}
        logger.info(
            "RADAR_SCAN_DIAGNOSTICS id=%s candidates=%s shortlist=%s passed=%s filtered=%s errors=%s",
            run.id, diagnostics.get("candidates", 0), diagnostics.get("shortlist", 0),
            diagnostics.get("passed", 0), diagnostics.get("filtered", 0), diagnostics.get("errors", 0),
        )
        if diagnostics.get("twelve_data_quota_exhausted"):
            # Twelve Data احتياطي فقط؛ لا نوقف الرادار ما دامت نتائج PanWatch
            # صالحة. نستمر بإرسال إشارات الأسهم ونكتفي بتسجيل حالة الحصة.
            logger.warning(
                "Twelve Data quota exhausted; continuing radar with PanWatch/primary data."
            )
        rows = scan_result.get("stocks", [])
        # Bound optional AI enrichment by the configured per-cycle quota.
        # AI is explanatory only; the technical radar and channel gate remain independent.
        ai_used = 0
        ai_budget = max(0, int(settings.ai_max_calls_per_cycle))
        # Quality Score is deterministic and runs before AI. Every candidate
        # receives the same weighted model; AI only explains the evidence later.
        for row in rows:
            try:
                row["quality_score"] = score_quality(row)
            except Exception:
                logger.exception("Quality score failed for %s; keeping safe neutral score.", row.get("symbol"))
                row["quality_score"] = score_quality({})
        # القناة: ننشر كل سهم أخرجه الرادار؛ الترتيب يحدد الأولوية فقط ولا يخفي بقية المرشحين.
        # يظهر في التقرير ما تحقق وما لم يتحقق، ولا يعني الرصد أن السهم فرصة مؤكدة.
        rows = sorted(
            rows,
            key=lambda r: (
                float((r.get("quality_score") or {}).get("score") or 0),
                float(r.get("opening_opportunity_score") or 0),
                float(r.get("intraday_confirmation_score") or 0),
                float(r.get("change_pct") or 0),
                float(r.get("momentum_rvol_10d") or 0),
                float(r.get("price") or 0) * float(r.get("volume") or 0),
            ),
            reverse=True,
        )
        logger.info("Stock radar scan completed: %d result(s); channel_limit=unlimited; diagnostics=%s", len(rows), diagnostics)

        # تحقق الشرعية لأفضل المرشحين بالتوازي؛ لا يغيّر ترتيب الرادار ولا بوابة السعر.
        shariah_map = {}
        sh_rows = rows[:5]
        sh_results = await asyncio.gather(
            *(asyncio.wait_for(check_shariah(str(x.get("symbol") or "").upper()), timeout=10.0) for x in sh_rows),
            return_exceptions=True,
        )
        for x, result in zip(sh_rows, sh_results):
            symbol = str(x.get("symbol") or "").upper()
            shariah_map[symbol] = result if isinstance(result, dict) else {
                "status": "unknown", "status_ar": "غير واضح / يحتاج تحقق", "verified": False,
                "message": "تعذر التحقق الآن؛ لم يتم تأليف أي نتيجة.", "sources": []
            }

        session_date = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

        async with SessionLocal() as db:
            # كل سهم اجتاز فلاتر الرادار يُرسل كتقرير مستقل.
            # لا نرسل جدول Daily Momentum مجمعًا؛ تفاصيل السهم وشروط اجتيازه
            # تظهر داخل تقريره الفردي عبر build_report().
            # جهّز الإشارات الحالية دفعة واحدة بدل SELECT لكل سهم.
            symbols = [str(r.get("symbol") or "").upper() for r in rows if r.get("symbol")]
            existing_map = {}
            cycle_stats = {"rows": len(rows), "skipped": 0, "reanalyzed": 0, "sent": 0, "failed": 0}
            if symbols:
                existing_rows = (await db.execute(
                    select(RadarSignal).where(
                        RadarSignal.session_date == session_date,
                        RadarSignal.symbol.in_(symbols),
                    )
                )).scalars().all()
                existing_map = {str(x.symbol).upper(): x for x in existing_rows}

            # حد القناة يومي، أما التطبيق فليس قائمة تاريخية ثابتة:
            # يعرض دائمًا فرص الرادار الحالية، وبحد أقصى 15 فرصة.
            # إذا فقد السهم شروط الرادار يُوسم غير نشط ويخرج من التطبيق،
            # وتدخل فرصة مؤهلة أخرى مكانه.
            daily_app_limit = max(1, int(settings.radar_app_daily_limit or 15))
            channel_daily_limit = 0  # Publish every detected candidate; no daily channel cap.
            daily_rows = (await db.execute(
                select(RadarSignal).where(RadarSignal.session_date == session_date)
            )).scalars().all()
            daily_channel_sent = sum(1 for x in daily_rows if x.telegram_message_id)
            # سقف التطبيق = 15 فرصة مؤكدة ونشطة حاليًا، وليس 15 سجلًا تاريخيًا.
            # نحسب القائمة الحالية من نتائج هذه الدورة فقط بعد نجاح الفحص.
            current_confirmed_symbols = {
                str(r.get("symbol") or "").upper()
                for r in rows
                if is_confirmed_opportunity(r)
            }
            app_active_symbols = {
                str(x.symbol).upper()
                for x in daily_rows
                if str(x.symbol or "").upper() in current_confirmed_symbols
                and is_current_active_opportunity(
                    json.loads(x.payload or "{}") if x.payload else {}
                )
            }
            app_active_count = len(app_active_symbols)
            # Track symbols promoted to the app during this cycle; initialize before any add().
            daily_app_symbols = set(app_active_symbols)

            # إذا اختفى سهم كان نشطًا من قائمة الفرص المؤكدة في دورة ناجحة،
            # نخرجه من التطبيق حتى تدخل فرصة مؤكدة أخرى مكانه. لا نغيّر سجلات
            # القناة المنشورة أو نتائج الأهداف؛ هذا يغيّر حالة الرصد داخل التطبيق فقط.
            if int(diagnostics.get("errors") or 0) == 0:
                for old in daily_rows:
                    old_symbol = str(old.symbol or "").upper()
                    if old_symbol not in current_confirmed_symbols:
                        try:
                            old_payload = json.loads(old.payload or "{}")
                        except Exception:
                            old_payload = {}
                        if old_payload.get("radar_active"):
                            old_payload["radar_active"] = False
                            old_payload["strategy_status"] = "inactive"
                            old_payload["strategy_inactive_reason"] = "فقد شروط التأكيد في دورة رادار لاحقة"
                            old.payload = json.dumps(old_payload, ensure_ascii=False)
                            logger.info(
                                "Radar active opportunity removed: %s | reason=lost_confirmation",
                                old_symbol,
                            )
                await db.commit()

            logger.info(
                "RADAR_DAILY_LIMITS session=%s app_current_limit=%d channel_sent=%d channel_limit=unlimited",
                session_date, daily_app_limit, daily_channel_sent,
            )

            # اجلب الأسعار الحية دفعةً واحدة بالتوازي. السعر الحي شرط نشر، لكنه
            # لا ينبغي أن يجعل 20-100 سهم ينتظرون بعضهم بالتسلسل.
            quote_sem = asyncio.Semaphore(10)
            async def _live_quote(row):
                symbol = str(row.get("symbol") or "").upper()
                async with quote_sem:
                    try:
                        classification = row.get("classification") or {}
                        is_extended_session = status.get("session") in {"premarket", "afterhours", "night"}
                        # Do not spend extended-quote API calls on every scanned
                        # symbol. Only candidates already confirmed by SAS need
                        # a session-specific quote for the Telegram gate.
                        needs_extended_quote = bool(
                            is_extended_session
                            and classification.get("opportunity_status") == "confirmed"
                            and classification.get("confirmation_ready")
                        )
                        q = await quote(
                            symbol,
                            prefer_extended=needs_extended_quote,
                            session=status.get("session"),
                        )
                        return symbol, q
                    except Exception:
                        logger.exception("Quote provider failed for %s; live quote unavailable.", symbol)
                        return symbol, {"symbol": symbol, "price": None, "source": "unavailable"}

            quote_pairs = await asyncio.gather(*(_live_quote(row) for row in rows), return_exceptions=False)
            live_quotes = dict(quote_pairs)
            channel_gate_passed = 0
            channel_app_only = 0
            gate_rejections = {}
            delivery_errors = {}
            # تشخيص حاسم للدورة: يوضح أين اختفت الفرصة بدل الاكتفاء بعدد النتائج النهائي.
            confirmation_stats = {
                "confirmed": 0,
                "watch": 0,
                "live_quote_unavailable": 0,
                "gate_passed": 0,
                "gate_rejected": 0,
            }

            # كل سهم مؤهل يظهر في التطبيق ضمن سقف اليوم؛ القناة لها سقف يومي مستقل.
            # لا نرسل جدول Daily Momentum مجمعًا؛ تفاصيل السهم وشروط اجتيازه
            # تظهر داخل تقريره الفردي عبر build_report().
            for row in rows:
                symbol = str(row.get("symbol") or "").upper()
                if not symbol:
                    continue

                existing = existing_map.get(symbol)
                # لا نكرر نفس السهم بلا سبب.
                if existing and existing.telegram_message_id:
                    try:
                        previous = json.loads(existing.payload or "{}")
                    except Exception:
                        previous = {}
                    # Preserve the original publication-time entry across duplicate
                    # refreshes; never replace it with a later quote.
                    for immutable_key in ("live_price", "live_price_source", "live_price_datetime"):
                        if previous.get(immutable_key) is not None:
                            row[immutable_key] = previous[immutable_key]
                    previous_volume = float(previous.get("volume") or 0)
                    current_volume = float(row.get("volume") or 0)
                    previous_change = float(previous.get("change_pct") or 0)
                    current_change = float(row.get("change_pct") or 0)
                    volume_jump = previous_volume > 0 and current_volume >= previous_volume * 2.0
                    price_jump = abs(current_change - previous_change) >= 5.0
                    if not (volume_jump or price_jump):
                        # حتى عند منع تكرار رسالة القناة، حدّث حالة السهم المحفوظ حسب شروطه الحالية.
                        q = live_quotes.get(symbol) or {"symbol": symbol, "price": None, "source": "unavailable"}
                        classification = row.get("classification") or {}
                        channel_ok, channel_reason = _radar_channel_gate(status, row, q, learning_profile)
                        # Count duplicate candidates in the funnel too. They are
                        # intentionally not re-sent, but omitting them here made a
                        # healthy duplicate-suppressed cycle look like zero detections.
                        if is_confirmed_opportunity(row):
                            confirmation_stats["confirmed"] += 1
                        else:
                            confirmation_stats["watch"] += 1
                        if q.get("price") is None:
                            confirmation_stats["live_quote_unavailable"] += 1
                        if channel_ok:
                            confirmation_stats["gate_passed"] += 1
                        else:
                            confirmation_stats["gate_rejected"] += 1
                            gate_rejections[channel_reason] = int(gate_rejections.get(channel_reason, 0)) + 1
                        confirmed_now = bool(
                            classification.get("opportunity_status") == "confirmed"
                            and classification.get("confirmation_ready")
                            and channel_ok
                        )
                        # A Telegram-published, confirmed signal must remain eligible for
                        # the app cards; the display cap must not silently hide channel posts.
                        app_cap_reached = False
                        row["channel_gate"] = {
                            "passed": bool(channel_ok),
                            "session": status.get("session"),
                            "reason": channel_reason,
                        }
                        row["radar_active"] = bool(confirmed_now and not app_cap_reached)
                        row["channel_delivery"] = {
                            "published": True,
                            "app_visible": bool(row["radar_active"]),
                            "reason": (
                                "فرصة مؤكدة وما زالت مستوفية للشروط"
                                if row["radar_active"]
                                else "لم يعد السهم يحقق شروط الفرصة المؤكدة"
                            ),
                        }
                        if row["radar_active"]:
                            if symbol not in app_active_symbols:
                                app_active_symbols.add(symbol)
                                app_active_count += 1
                            daily_app_symbols.add(symbol)
                        elif symbol in app_active_symbols:
                            app_active_symbols.discard(symbol)
                            app_active_count = max(0, app_active_count - 1)
                        try:
                            existing.payload = json.dumps(row, ensure_ascii=False)
                            await db.commit()
                        except Exception:
                            await db.rollback()
                            logger.exception("Radar duplicate state refresh failed: %s", symbol)
                        cycle_stats["skipped"] += 1
                        _radar_seen.add(symbol)
                        logger.info(
                            "Radar duplicate skipped: %s | reason=existing_signal_same_session volume_jump=%s price_jump=%s active=%s",
                            symbol, volume_jump, price_jump, row["radar_active"],
                        )
                        continue
                    cycle_stats["reanalyzed"] += 1
                    logger.info("Radar reanalysis triggered: %s | volume_jump=%s price_jump=%s", symbol, volume_jump, price_jump)
                elif existing:
                    cycle_stats["reanalyzed"] += 1
                    logger.info("Radar pending candidate rechecked: %s", symbol)

                q = live_quotes.get(symbol) or {"symbol": symbol, "price": None, "source": "unavailable"}
                # Freeze the exact quote used by the publication gate as the trade entry.
                # Keep the scanner's discovery price separate; it may be a prior daily close.
                if existing and existing.telegram_message_id:
                    # Re-analysis of a published signal must not reset its entry.
                    try:
                        prior_payload = json.loads(existing.payload or "{}")
                    except Exception:
                        prior_payload = {}
                    for immutable_key in ("live_price", "live_price_source", "live_price_datetime"):
                        if prior_payload.get(immutable_key) is not None:
                            row[immutable_key] = prior_payload[immutable_key]
                else:
                    try:
                        live_entry = float(q.get("price"))
                        if math.isfinite(live_entry) and live_entry > 0 and not q.get("stale"):
                            row["live_price"] = live_entry
                            row["live_price_source"] = q.get("source")
                            row["live_price_datetime"] = q.get("datetime")
                        else:
                            row.pop("live_price", None)
                    except (TypeError, ValueError, OverflowError):
                        row.pop("live_price", None)
                # لا نستخدم لقطة الاكتشاف كبديل للسعر الحي عند النشر.
                if q.get("price") is None:
                    logger.warning("Radar live quote unavailable; keeping candidate in watchlist: %s source=%s", symbol, q.get("source"))
                classification = row.get("classification") or {}
                confirmed_opportunity = is_confirmed_opportunity(row)
                if confirmed_opportunity:
                    confirmation_stats["confirmed"] += 1
                else:
                    confirmation_stats["watch"] += 1
                if q.get("price") is None:
                    confirmation_stats["live_quote_unavailable"] += 1
                tech = {
                    **(row.get("targets") or {}),
                    "radar_checks": row.get("radar_checks") or {},
                    "market_session": status.get("label_ar"),
                    "market_session_code": status.get("session"),
                }

                channel_ok, channel_reason = _radar_channel_gate(status, row, q, learning_profile)
                if not channel_ok:
                    confirmation_stats["gate_rejected"] += 1
                    gate_rejections[channel_reason] = int(gate_rejections.get(channel_reason, 0)) + 1
                    cycle_stats["skipped"] += 1
                    row["channel_gate"] = {
                        "passed": False,
                        "session": status.get("session"),
                        "reason": channel_reason,
                    }
                    row["radar_active"] = False
                    if symbol in app_active_symbols:
                        app_active_symbols.discard(symbol)
                        app_active_count = max(0, app_active_count - 1)
                    # Keep rejected-but-promising candidates as watch records.
                    # They do not generate Telegram messages, but they are
                    # rechecked on the next cycle so a real confirmation is not lost.
                    try:
                        if existing:
                            existing.payload = json.dumps(row, ensure_ascii=False)
                        else:
                            existing = RadarSignal(
                                symbol=symbol,
                                session_date=session_date,
                                payload=json.dumps(row, ensure_ascii=False),
                            )
                            db.add(existing)
                        await db.commit()
                    except Exception:
                        await db.rollback()
                        logger.exception("Radar watch candidate persistence failed: %s", symbol)
                    # Unconfirmed candidates remain in the app/database only.
                    # A failed gate must NEVER publish a watch/speculative report to the channel.
                    row["channel_delivery"] = {
                        "published": False,
                        "app_visible": False,
                        "reason": "لم تكتمل شروط التأكيد؛ محفوظ للمتابعة فقط",
                    }
                    try:
                        if existing is not None:
                            existing.payload = json.dumps(row, ensure_ascii=False)
                        await db.commit()
                    except Exception:
                        await db.rollback()
                        logger.exception("Radar watch candidate persistence failed: %s", symbol)
                    _radar_seen.add(symbol)
                    logger.info(
                        "Radar candidate held from channel: %s | session=%s | gate_reason=%s",
                        symbol, status.get("session"), channel_reason,
                    )
                    continue

                channel_gate_passed += 1
                confirmation_stats["gate_passed"] += 1
                # Keep every confirmed signal published to Telegram visible in app cards.
                # The UI display cap must not create a channel/app mismatch.
                app_cap_reached = False
                row["channel_gate"] = {
                    "passed": True,
                    "session": status.get("session"),
                    "reason": channel_reason,
                }
                # Keep active saved opportunities strictly limited to confirmed setups.
                # Watch/history records remain stored for audit and outcome tracking only.
                row["radar_active"] = bool(confirmed_opportunity and not app_cap_reached)
                if not confirmed_opportunity:
                    row["channel_delivery"] = {
                        "published": True,
                        "app_visible": False,
                        "reason": "لم يعد السهم يحقق شروط الفرصة المؤكدة؛ الاحتفاظ بالسجل التاريخي فقط",
                        "limit": None,
                    }
                elif app_cap_reached:
                    row["channel_delivery"] = {
                        "published": True,
                        "app_visible": False,
                        "reason": "تم النشر للقناة؛ لا يُخفى بسبب حد عرض البطاقات",
                        "limit": daily_app_limit,
                    }
                else:
                    if symbol not in app_active_symbols:
                        app_active_symbols.add(symbol)
                        app_active_count += 1
                    daily_app_symbols.add(symbol)
                    row["channel_delivery"] = {
                        "published": True,
                        "app_visible": True,
                        "rank": daily_channel_sent + 1,
                        "limit": None,
                    }

                # AI enrichment runs only after the technical radar has already
                # selected the candidate. It cannot create a signal, target,
                # stop, or price level; it only explains supplied evidence.
                if ai_used < ai_budget:
                    try:
                        fundamentals = await company_fundamentals(symbol)
                        # TipRanks دليل تحليلي إضافي للذكاء الاصطناعي فقط.
                        # لا يدخل في بوابة الرادار ولا ينشئ سعراً/هدفاً/وقفاً.
                        from .news import tipranks_analysis
                        tipranks_data = await tipranks_analysis(symbol)
                        ai_analysis = await analyze_stock(
                            symbol,
                            company={
                                "name": row.get("name") or symbol,
                                "exchange": row.get("exchange"),
                            },
                            news=row.get("news_items") or [],
                            fundamentals=fundamentals,
                            tipranks=tipranks_data,
                            market={
                                "momentum_section": row.get("momentum_section"),
                                "quality_score": row.get("quality_score"),
                                "daily_change_pct": row.get("change_pct"),
                                "relative_volume_10d": row.get("momentum_rvol_10d"),
                                "relative_volume_threshold": row.get("momentum_rvol_threshold"),
                                "session_verified": row.get("momentum_session_verified"),
                                "earnings_within_5_days": row.get("earnings_within_5_days"),
                                "radar_gate": {
                                    "momentum": bool((row.get("radar_checks") or {}).get("momentum")),
                                    "sas_core": bool((row.get("radar_checks") or {}).get("sas_core")),
                                    "liquidity": bool((row.get("radar_checks") or {}).get("liquidity")),
                                    "target": bool((row.get("radar_checks") or {}).get("target")),
                                    "live_levels": bool((row.get("radar_checks") or {}).get("live_levels")),
                                    "risk_reward_warning": bool((row.get("radar_checks") or {}).get("risk_reward_warning")),
                                },
                            },
                        )
                        row["ai_analysis"] = ai_analysis
                        ai_used += 1
                        tech = {
                            **tech,
                            "ai_analysis": ai_analysis,
                            "fundamentals": fundamentals,
                            "news_items": row.get("news_items") or [],
                        "quality_score": row.get("quality_score"),
                            "tipranks_analysis": tipranks_data,
                        }
                        if ai_analysis.get("enabled"):
                            logger.info(
                                "AI radar analysis ready: %s | provider=%s",
                                symbol, ai_analysis.get("provider"),
                            )
                    except Exception:
                        ai_used += 1
                        logger.exception("AI radar enrichment failed: %s", symbol)
                else:
                    tech = {
                        **tech,
                        "ai_analysis": {
                            "enabled": False,
                            "status": "cycle_budget",
                            "key_takeaway": "تم تجاوز حد استدعاءات الذكاء الاصطناعي لهذه الدورة لحماية الحصة."
                        },
                        "news_items": row.get("news_items") or [],
                    }

                # ثبّت بيانات السوق الأساسية داخل التقرير لكل إشارة، حتى لو لم نستخدم AI.
                # لا ننشئ float أو "أسهم متاحة" من التخمين؛ نعرض فقط الأسهم القائمة إذا وفرها المصدر.
                tech.update({
                    "shariah": shariah_map.get(symbol) or {
                        "status": "unknown", "status_ar": "غير واضح / يحتاج تحقق",
                        "verified": False,
                        "message": "لم تتوفر نتيجة مباشرة؛ لم يتم تأليف حكم.",
                        "sources": [],
                    },
                    "volume": row.get("volume"),
                    "dollar_volume": (
                        float(q.get("price") or row.get("live_price") or row.get("price") or 0)
                        * float(row.get("volume") or 0)
                        if float(q.get("price") or row.get("live_price") or row.get("price") or 0) > 0
                        and float(row.get("volume") or 0) > 0
                        else None
                    ),
                    "exchange": row.get("exchange") or q.get("exchange"),
                    "live_price_source": q.get("source") or row.get("live_price_source"),
                    "fundamentals": tech.get("fundamentals") or {},
                })
                # Fill report-only fields from independent providers. This never changes radar selection.
                try:
                    from .stock_report_enrichment import enrich_stock_report_data
                    extra_data = await enrich_stock_report_data(symbol)
                    if extra_data:
                        fundamentals = dict(tech.get("fundamentals") or {})
                        if extra_data.get("float_shares") is not None:
                            tech["float_shares"] = extra_data["float_shares"]
                            fundamentals["float_shares"] = extra_data["float_shares"]
                            fundamentals["float_source"] = extra_data.get("float_source")
                        if extra_data.get("ctb") is not None:
                            fundamentals["ctb"] = extra_data["ctb"]
                            fundamentals["ctb_source"] = extra_data.get("ctb_source")
                        if extra_data.get("filing") and not any(
                            tech.get(k) or fundamentals.get(k)
                            for k in ("filing", "latest_filing", "filing_type", "sec_filing", "filing_status")
                        ):
                            tech["latest_filing"] = extra_data["filing"]
                            tech["filing_url"] = extra_data.get("filing_url")
                            tech["filing_source"] = extra_data.get("filing_source")
                        if extra_data.get("shares_available_to_borrow") is not None:
                            tech["shares_available_to_borrow"] = extra_data["shares_available_to_borrow"]
                            fundamentals["shares_available_to_borrow"] = extra_data["shares_available_to_borrow"]
                        tech["fundamentals"] = fundamentals
                        tech["report_enrichment"] = {
                            "checked_at": extra_data.get("enrichment_checked_at"),
                            "float_source": extra_data.get("float_source"),
                            "ctb_source": extra_data.get("ctb_source"),
                            "filing_source": extra_data.get("filing_source"),
                            "borrow_availability_source": extra_data.get("borrow_availability_source"),
                        }
                except Exception:
                    logger.exception("Stock report data enrichment failed: %s", symbol)

                # SEC filings are post-qualification context only; they never affect radar gates.
                try:
                    from .sec_edgar import sec_company_intelligence
                    sec_context = await asyncio.wait_for(sec_company_intelligence(symbol), timeout=9.0)
                    if isinstance(sec_context, dict) and sec_context.get("available"):
                        filings = sec_context.get("filings") if isinstance(sec_context.get("filings"), list) else []
                        tech["sec_edgar"] = {
                            "source": "SEC EDGAR",
                            "filings": filings[:3],
                            "updated_at": sec_context.get("updated_at"),
                            "status": "ok",
                        }
                        row["sec_edgar"] = tech["sec_edgar"]
                except Exception as exc:
                    logger.info("SEC radar context unavailable symbol=%s error=%s", symbol, type(exc).__name__)

                tech["channel_gate"] = row.get("channel_gate") or {
                    "passed": True,
                    "session": status.get("session"),
                    "reason": channel_reason,
                }
                tech["radar_candidate_status"] = (
                    "اجتاز بوابة النشر الفنية — لا يضمن نجاح الصفقة"
                    if classification.get("opportunity_status") == "confirmed" and classification.get("confirmation_ready")
                    else "مرشح مرصود؛ بعض شروط التأكيد لم تكتمل"
                )
                tech["quality_score"] = row.get("quality_score")

                # Enrich the per-stock report with corporate-action evidence.
                # This is display-only: it never changes the scanner's qualification.
                try:
                    from .news import yahoo_corporate_actions
                    actions = await yahoo_corporate_actions(symbol)
                    split_rows = actions.get("splits") if isinstance(actions, dict) else []
                    split_rows = split_rows if isinstance(split_rows, list) else []
                    reverse_splits = [
                        event for event in split_rows
                        if isinstance(event, dict) and event.get("label_ar") == "تقسيم عكسي"
                    ]
                    latest_reverse_split = reverse_splits[0] if reverse_splits else None
                    tech["corporate_actions"] = {
                        "status": actions.get("status", "unavailable") if isinstance(actions, dict) else "unavailable",
                        "source": actions.get("source", "Yahoo Finance") if isinstance(actions, dict) else "Yahoo Finance",
                        "reverse_split": bool(latest_reverse_split),
                        "reverse_split_date": latest_reverse_split.get("date") if latest_reverse_split else None,
                        "reverse_split_ratio": latest_reverse_split.get("ratio") if latest_reverse_split else None,
                        "verified": bool(latest_reverse_split and actions.get("status") == "ok"),
                    }
                except Exception:
                    logger.exception("Corporate-action report enrichment failed: %s", symbol)
                    tech["corporate_actions"] = {"status": "unavailable", "verified": False}
                tech = await _attach_reverse_split_data(tech, symbol)
                # Persist verified corporate-action context with the signal so the
                # outcome monitor can invalidate pre-split levels safely.
                row["corporate_actions"] = tech.get("corporate_actions") or {}
                report = _compact_radar_report(symbol, q, tech, classification, row)

                try:
                    # احفظ نتيجة الرادار أولاً حتى تبقى بيانات السهم ظاهرة في
                    # Mini App حتى لو تعذر إرسال رسالة Telegram مؤقتًا.
                    if existing:
                        existing.payload = json.dumps(row, ensure_ascii=False)
                    else:
                        existing = RadarSignal(
                            symbol=symbol,
                            session_date=session_date,
                            payload=json.dumps(row, ensure_ascii=False),
                        )
                        db.add(existing)
                    await db.commit()

                    message_id = None
                    delivery_error = None
                    duplicate_speculative = False
                    # Cross-radar dedupe: speculative report already delivered this symbol today.
                    speculative_key = f"spec:{session_date}:{symbol}"[:64]
                    if (await db.execute(
                        select(ScheduledReport).where(ScheduledReport.report_key == speculative_key)
                    )).scalars().first():
                        duplicate_speculative = True
                        cycle_stats["skipped"] += 1
                        logger.info("Radar channel duplicate suppressed by speculative radar: %s", symbol)
                    else:
                        for delivery_attempt in range(1, 3):
                            try:
                                result = await send_message(settings.telegram_channel_id, report)
                                message_id = result.get("message_id") if isinstance(result, dict) else None
                                if message_id:
                                    break
                                delivery_error = "Telegram لم يُرجع message_id"
                            except Exception as exc:
                                delivery_error = f"{type(exc).__name__}: {str(exc)[:300]}"
                                logger.exception("Radar Telegram delivery failed: symbol=%s attempt=%d/2", symbol, delivery_attempt)
                                if delivery_attempt < 2:
                                    await asyncio.sleep(1.0)
                    if not message_id and not duplicate_speculative:
                        cycle_stats["failed"] += 1
                        delivery_errors[symbol] = delivery_error or "سبب إرسال غير معروف"
                        logger.error("RADAR_CHANNEL_DELIVERY_FAILED symbol=%s error=%s", symbol, delivery_errors[symbol])

                    if message_id:
                        existing.telegram_message_id = int(message_id)
                        await db.commit()

                    if message_id:
                        cycle_stats["sent"] += 1
                        daily_channel_sent += 1
                    _radar_seen.add(symbol)
                    logger.info(
                        "Radar signal persisted: %s | telegram_message_id=%s",
                        symbol, message_id,
                    )
                except Exception:
                    cycle_stats["failed"] += 1
                    await db.rollback()
                    logger.exception("Radar persistence failed: %s", symbol)
                    continue

                logger.info(
                    "Stock radar delivery summary: rows=%d skipped=%d reanalyzed=%d sent=%d failed=%d",
                    cycle_stats["rows"],
                    cycle_stats["skipped"],
                    cycle_stats["reanalyzed"],
                    cycle_stats["sent"],
                    cycle_stats["failed"],
                )

        # Publish the no-opportunity notice only after a completed, healthy scan
        # with no channel-qualified candidates. Persist the once-per-session key
        # so process/container restarts cannot spam the channel.
        scan_errors = int(diagnostics.get("errors") or 0)
        no_channel_opportunity = channel_gate_passed == 0 and cycle_stats.get("sent", 0) == 0
        if no_channel_opportunity and scan_errors == 0 and settings.telegram_channel_id:
            no_opportunity_key = f"radar-no-op:{session_date}"[:64]
            try:
                async with SessionLocal() as status_db:
                    already_notified = (await status_db.execute(
                        select(ScheduledReport).where(
                            ScheduledReport.report_key == no_opportunity_key
                        )
                    )).scalars().first()
                    if already_notified is None:
                        await send_message(settings.telegram_channel_id, RADAR_STATUS)
                        status_db.add(ScheduledReport(report_key=no_opportunity_key))
                        await status_db.commit()
                        _radar_no_opportunity_announced = True
                        _radar_no_opportunity_last_sent = time.monotonic()
                        logger.info(
                            "Stock radar no-opportunity status sent once for session=%s cycle=%s.",
                            session_date, run.id,
                        )
                    else:
                        logger.info(
                            "Stock radar no-opportunity status suppressed: already sent for session=%s.",
                            session_date,
                        )
            except Exception as exc:
                logger.exception(
                    "Stock radar no-opportunity status failed; continuing radar cycle: %s",
                    exc,
                )
        elif scan_errors:
            logger.warning(
                "Stock radar no-opportunity status suppressed because scan had errors: cycle=%s errors=%s.",
                run.id, scan_errors,
            )
            try:
                source_errors = diagnostics.get("discovery_source_errors") or {}
                error_text = "، ".join(
                    f"{html.escape(str(k))}: {html.escape(str(v)[:120])}"
                    for k, v in list(source_errors.items())[:5]
                ) or "راجع سجلات مزودي البيانات في آخر دورة"
                await _notify_radar_admin_once(
                    f"radar-admin-error:{session_date}",
                    "\n".join([
                        "🚨 <b>SAS PRO | تنبيه خلل في الرادار</b>",
                        f"📅 الجلسة: {session_date}",
                        f"🔎 المرشحون: {int(diagnostics.get('candidates') or 0)}",
                        f"🧪 القائمة المختصرة: {int(diagnostics.get('shortlist') or 0)}",
                        f"⚠️ أخطاء الفحص: {scan_errors}",
                        f"مصادر البيانات: {error_text}",
                        "لم تُرسل رسالة فرص للقناة لأن دورة البيانات لم تكن سليمة بالكامل.",
                    ]),
                )
            except Exception:
                logger.exception("Radar admin scan-error alert failed")
        elif channel_gate_passed == 0 and rows:
            try:
                reasons = sorted(
                    gate_rejections.items(),
                    key=lambda item: item[1],
                    reverse=True,
                )[:5]
                reason_text = "\n".join(
                    f"• {html.escape(str(reason))}: {int(count)}"
                    for reason, count in reasons
                ) or "لم يسجل سبب رفض واضح"
                await _notify_radar_admin_once(
                    f"radar-admin-gate:{session_date}",
                    "\n".join([
                        "⚠️ <b>SAS PRO | لا توجد رسائل اجتازت بوابة القناة</b>",
                        f"📅 الجلسة: {session_date}",
                        f"📊 نتائج المحرك: {len(rows)}",
                        f"🛡️ اجتازت البوابة: {channel_gate_passed}",
                        "أكثر أسباب المنع:",
                        reason_text,
                        "لم يتم تخفيف شروط التأكيد أو إرسال إشارات غير مكتملة.",
                    ]),
                )
            except Exception:
                logger.exception("Radar admin gate-rejection alert failed")

        top = [
            {
                "symbol": str(x.get("symbol") or ""),
                "score": x.get("opening_opportunity_score"),
                "quality_score": (x.get("quality_score") or {}).get("score"),
                "quality_label": (x.get("quality_score") or {}).get("label"),
                "change_pct": x.get("live_change_pct") if x.get("live_change_pct") is not None else x.get("change_pct"),
                "rvol": (x.get("classification") or {}).get("rvol"),
                "quote_price": x.get("live_price"),
                "quote_source": x.get("live_price_source"),
                "channel_gate": (x.get("channel_gate") or {}).get("passed"),
                "channel_gate_reason": (x.get("channel_gate") or {}).get("reason"),
                "delivery": (x.get("channel_delivery") or {}).get("published"),
            }
            for x in rows[:10]
        ]
        # أي سهم من رصد اليوم لم يعد ضمن النتائج المؤهلة الحالية يخرج من التطبيق.
        # لا نحذف السجل التاريخي؛ فقط نعطله حتى يبقى Forward Test محفوظًا.
        current_active_symbols = {
            str(x.get("symbol") or "").upper()
            for x in rows
            if str(x.get("symbol") or "").strip() and is_current_active_opportunity(x)
        }
        # لا نغيّر الحالة عند وجود أخطاء في المسح: قد تكون البيانات ناقصة فقط.
        # بعد دورة ناجحة، نعطّل كل فرصة قديمة فقدت الشروط (حتى من جلسات سابقة)
        # مع إبقاء السجل ونتائج الأهداف محفوظة للتقارير والإحصاءات التاريخية.
        if int(diagnostics.get("errors") or 0) == 0:
            try:
                all_signals = (await db.execute(select(RadarSignal))).scalars().all()
                for signal in all_signals:
                    symbol = str(signal.symbol or "").upper()
                    same_session = signal.session_date == session_date
                    should_be_active = same_session and symbol in current_active_symbols
                    try:
                        payload = json.loads(signal.payload or "{}")
                    except (TypeError, ValueError):
                        payload = {}
                    if not isinstance(payload, dict):
                        payload = {}
                    if should_be_active and is_current_active_opportunity(payload):
                        continue
                    if payload.get("radar_active") or payload.get("strategy_status") != "inactive":
                        payload["radar_active"] = False
                        payload["strategy_status"] = "inactive"
                        payload["strategy_inactive_reason"] = (
                            "فقد شروط الفرصة المؤكدة في آخر دورة رصد ناجحة"
                        )
                        signal.payload = json.dumps(payload, ensure_ascii=False)
                await db.commit()
            except Exception:
                await db.rollback()
                logger.exception("Radar active-state refresh failed")

        diagnostics["confirmation_stats"] = confirmation_stats
        diagnostics["gate_rejections"] = gate_rejections
        diagnostics["delivery_errors"] = delivery_errors
        diagnostics["delivery_summary"] = {
            "sent": cycle_stats["sent"],
            "failed": cycle_stats["failed"],
            "errors": len(delivery_errors),
        }
        logger.info(
            "RADAR_FUNNEL id=%s candidates=%d shortlist=%d passed=%d conditional_plan_pass=%d confirmed=%d watch=%d quote_missing=%d gate_passed=%d gate_rejected=%d sent=%d delivery_failed=%d rejections=%s",
            run.id,
            int(diagnostics.get("candidates") or 0),
            int(diagnostics.get("shortlist") or 0),
            int(diagnostics.get("passed") or 0),
            int((diagnostics.get("filter_counts") or {}).get("conditional_plan_pass") or 0),
            confirmation_stats["confirmed"],
            confirmation_stats["watch"],
            confirmation_stats["live_quote_unavailable"],
            confirmation_stats["gate_passed"],
            confirmation_stats["gate_rejected"],
            cycle_stats["sent"],
            len(delivery_errors),
            gate_rejections,
        )
        await finish_cycle(
            "success",
            diagnostics,
            gate_passed=channel_gate_passed,
            sent=cycle_stats["sent"],
            app_only=channel_app_only,
            gate_rejections=gate_rejections,
            top_opportunities=top,
        )
        if delivery_errors:
            logger.error("RADAR_CHANNEL_DELIVERY_SUMMARY failed=%d details=%s", len(delivery_errors), delivery_errors)
            try:
                detail_text = "\n".join(
                    f"• {html.escape(str(symbol))}: {html.escape(str(error)[:180])}"
                    for symbol, error in list(delivery_errors.items())[:8]
                )
                await _notify_radar_admin_once(
                    f"radar-admin-delivery:{session_date}",
                    "\n".join([
                        "🚨 <b>SAS PRO | تعذر تسليم بعض تقارير الرادار</b>",
                        f"📅 الجلسة: {session_date}",
                        f"❌ الرسائل الفاشلة: {len(delivery_errors)}",
                        detail_text,
                    ]),
                )
            except Exception:
                logger.exception("Radar admin delivery-error alert failed")
    except Exception as exc:
        logger.exception("Stock radar cycle failed.")
        await finish_cycle("failed", locals().get("diagnostics") or {}, error=exc)
        try:
            await _notify_radar_admin_once(
                f"radar-admin-cycle-failed:{session_date}",
                "\n".join([
                    "🚨 <b>SAS PRO | فشلت دورة الرادار</b>",
                    f"📅 الجلسة: {session_date}",
                    f"🆔 الدورة: {run.id}",
                    f"❌ الخطأ: {html.escape(type(exc).__name__)}",
                    f"التفاصيل: {html.escape(str(exc)[:500])}",
                    "سيحاول المجدول إعادة الفحص تلقائيًا وفق سياسة المحاولات.",
                ]),
            )
        except Exception:
            logger.exception("Radar admin cycle-failure alert failed")
        return



async def weekly_radar_report():
    """Saturday report reconciled from persisted radar signals, outcomes and scan runs."""
    if not settings.telegram_channel_id or not settings.telegram_bot_token:
        return
    now = datetime.now(ZoneInfo("Asia/Riyadh"))
    if now.weekday() != 5 or now.hour < 12:
        return
    # Versioned key permits one corrected replacement after the legacy report.
    report_key = f"weekly-radar-v2:{now.strftime('%Y-%m-%d')}"
    async with SessionLocal() as db:
        exists = (await db.execute(
            select(ScheduledReport).where(ScheduledReport.report_key == report_key)
        )).scalars().first()
        if exists:
            return

        end = now.date().isoformat()
        start = (now.date() - timedelta(days=6)).isoformat()

        # RadarSignal is the source of truth for opportunities saved by the radar.
        # Do not derive the weekly total from RadarOutcome: outcome rows may be
        # missing while an opportunity is still validly persisted.
        signals = (await db.execute(
            select(RadarSignal)
            .where(RadarSignal.session_date >= start, RadarSignal.session_date <= end)
            .order_by(RadarSignal.session_date.asc(), RadarSignal.created_at.asc())
        )).scalars().all()
        signal_ids = [x.id for x in signals]
        outcomes = (await db.execute(
            select(RadarOutcome)
            .where(RadarOutcome.radar_signal_id.in_(signal_ids))
            .order_by(RadarOutcome.session_date.asc())
        )).scalars().all() if signal_ids else []
        outcome_by_signal = {x.radar_signal_id: x for x in outcomes}

        # Include run diagnostics so a zero-signal week can be distinguished
        # from a radar that did not execute or whose discovery sources failed.
        runs = (await db.execute(
            select(RadarRun)
            .where(RadarRun.session_date >= start, RadarRun.session_date <= end)
            .order_by(RadarRun.started_at.asc())
        )).scalars().all()

        signal_payloads = {}
        channel_qualified = []
        for signal in signals:
            try:
                payload = json.loads(signal.payload or "{}")
            except (TypeError, ValueError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            signal_payloads[signal.id] = payload
            gate = payload.get("channel_gate") or {}
            if isinstance(gate, dict) and gate.get("passed") is True:
                channel_qualified.append(signal)

        reached = [x for x in outcomes if int(x.achieved_target or 0) > 0]
        stopped = [x for x in outcomes if x.status == "failed"]
        active = [x for x in outcomes if x.status in ("active", "target1", "target2", "target3", "target4")]
        expired_without_target = [x for x in outcomes if x.status == "expired" and not int(x.achieved_target or 0)]
        untracked = [x for x in signals if x.id not in outcome_by_signal]

        quality_records = []
        for signal in signals:
            payload = signal_payloads[signal.id]
            outcome = outcome_by_signal.get(signal.id)
            quality_value = payload.get("quality_score")
            if isinstance(quality_value, dict):
                quality_value = quality_value.get("score")
            quality_records.append({
                "quality_score": quality_value,
                "status": outcome.status if outcome is not None else "untracked",
                "achieved_target": outcome.achieved_target if outcome is not None else 0,
            })
        quality_summary = summarize_quality_outcomes(quality_records)

        run_candidates = sum(int(x.candidates or 0) for x in runs)
        run_shortlist = sum(int(x.shortlist or 0) for x in runs)
        run_passed = sum(int(x.passed or 0) for x in runs)
        run_gate_passed = sum(int(x.channel_gate_passed or 0) for x in runs)
        run_sent = sum(int(x.channel_sent or 0) for x in runs)
        run_errors = sum(int(x.errors or 0) for x in runs)
        lines = report_header(
            "التقرير الأسبوعي للرادار الموحد",
            subtitle=f"الفترة: {start} → {end}",
            as_of=riyadh_timestamp(),
        )
        lines += [
            "🕛 موعد التقرير: السبت | 12:00 ظهرًا 🇸🇦",
            "",
            f"🔄 دورات الفحص المسجلة: <b>{len(runs)}</b>",
            f"🔎 إجمالي المرشحين في دورات الفحص: <b>{run_candidates}</b>",
            f"🧪 القائمة المختصرة: <b>{run_shortlist}</b>",
            f"✅ اجتازت الفلاتر الفنية حسب سجلات الدورات: <b>{run_passed}</b>",
            f"🛡️ اجتازت بوابة القناة حسب سجلات الدورات: <b>{run_gate_passed}</b>",
            f"📨 رسائل القناة المرسلة حسب سجلات الدورات: <b>{run_sent}</b>",
            f"⚠️ أخطاء الفحص المسجلة: <b>{run_errors}</b>",
            "",
            f"📌 سجلات الأسهم المحفوظة في الرادار: <b>{len(signals)}</b>",
            f"✅ إشارات اجتازت بوابة القناة: <b>{len(channel_qualified)}</b>",
            f"🎯 حققت هدفًا فعليًا: <b>{len(reached)}</b>",
            f"🛑 أوقفت/فشلت: <b>{len(stopped)}</b>",
            f"⏳ لها سجل متابعة نشط: <b>{len(active)}</b>",
            f"⌛ انتهت مدة الرصد دون هدف: <b>{len(expired_without_target)}</b>",
            f"🧾 محفوظة دون سجل نتائج متابعة: <b>{len(untracked)}</b>",
            "",
            "🧪 <b>جودة الرادار حسب Quality Score</b>",
        ]
        for label in ("85-100", "75-84", "65-74", "under-65"):
            q = quality_summary[label]
            rate = f"{q['success_rate']:.1f}%" if q["success_rate"] is not None else "لا توجد حالات مكتملة"
            lines.append(
                f"• {label}: حققت هدفًا {q['success']} | فشل/وقف {q['failure']} | نشطة {q['active']} | منتهية بلا هدف {q['expired']} | غير مصنفة/غير متابعة {q['unclassified']} | نسبة الهدف {rate}"
            )
        lines.extend(["", "🏆 <b>الأسهم التي حققت أهدافها</b>"])
        if reached:
            lines.extend(
                f"• {x.symbol} — تحقق الهدف {int(x.achieved_target)}"
                + (f" — السعر الأخير المرصود {_money(x.current_price)}" if x.current_price else "")
                for x in reached
            )
        else:
            lines.append("• لا توجد حالات هدف محققة مسجلة.")
        lines += [
            "",
            "━━━━━━━━━━━━━━━━━━",
            "ℹ️ إجمالي الأسهم المحفوظة مأخوذ من radar_signals، ونتائج الأهداف من radar_outcomes، وتشخيص الفحص من radar_runs. السجل الذي لا يملك نتيجة متابعة لا يُحسب فشلًا ولا نجاحًا.",
            "⚠️ نسبة الهدف = الإشارات التي لامست هدفًا ÷ (الإشارات التي لامست هدفًا + حالات الوقف). المنتهية بلا هدف والنشطة وغير المتابعة مستبعدة من المقام.",
        ]
        lines += report_footer(kind="stock")
        await send_message(settings.telegram_channel_id, "\n".join(lines))
        db.add(ScheduledReport(report_key=report_key))
        await db.commit()


# Compatibility export: the scheduler now lives in app/scheduler.py.
# Keep this import so existing callers that import scheduler from jobs.py continue to work.
from .scheduler import scheduler
