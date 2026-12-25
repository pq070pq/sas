import asyncio
import json
"""SAS PRO scheduler orchestration.

This module owns timing/orchestration only. Business operations remain in their
respective modules and are imported lazily from app.jobs to preserve backwards
compatibility during the incremental refactor.
"""
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from sqlalchemy import select

from .config import settings
from .holiday_radar import publish_holiday_radar, publish_btc_holiday_update
from .holiday_news import publish_holiday_news
from .globenewswire import publish_globenewswire_news
from .market_calendar import market_status
from .maintenance import cleanup_old_data
from .timeutil import utcnow, aware
from .db import SessionLocal, RadarRun
from .market_brief import publish_market_brief
from .radar_learning import learn_radar_profile

logger = logging.getLogger(__name__)

# Graceful container shutdown: finish the in-flight radar cycle before exiting.
_shutdown_requested = asyncio.Event()


def request_scheduler_shutdown():
    """Ask the scheduler to exit after its current cycle completes."""
    _shutdown_requested.set()


async def recover_interrupted_radar_runs():
    """Close every prior-process radar run left 'running' before this scheduler starts."""
    now = utcnow()
    recovered = 0
    try:
        async with SessionLocal() as db:
            result = await db.execute(
                select(RadarRun).where(RadarRun.status == "running")
            )
            rows = result.scalars().all()
            for run in rows:
                started = aware(run.started_at)
                run.status = "failed"
                run.finished_at = now
                run.duration_seconds = (
                    round(max(0.0, (now - started).total_seconds()), 2)
                    if started is not None else None
                )
                run.error_type = "InterruptedRadarRun"
                run.error_message = (
                    "انقطعت دورة الرادار قبل اكتمالها بسبب إعادة تشغيل المجدول أو الخدمة؛ "
                    "لم تُحتسب كمسح ناجح."
                )
                try:
                    diagnostics = json.loads(run.diagnostics or "{}")
                except (TypeError, ValueError):
                    diagnostics = {}
                if not isinstance(diagnostics, dict):
                    diagnostics = {}
                diagnostics["interrupted_run_recovery"] = {
                    "recovered_at": now.isoformat(),
                    "reason": "prior_scheduler_process_stopped",
                }
                run.diagnostics = json.dumps(diagnostics, ensure_ascii=False)
                db.add(run)
                recovered += 1
            if recovered:
                await db.commit()
        if recovered:
            logger.warning(
                "RADAR_RECOVERY: marked %d prior-process running cycle(s) as failed.",
                recovered,
            )
        else:
            logger.info("RADAR_RECOVERY: no interrupted radar cycles found.")
    except Exception:
        logger.exception("RADAR_RECOVERY: could not reconcile interrupted radar runs.")
        return 0
    return recovered



async def run_speculative_radar_cycle():
    """Run the speculative radar independently; its failure must not stop the main scheduler."""
    try:
        from .speculative_radar import speculative_radar_cycle
        result = await speculative_radar_cycle()
        logger.info("Scheduler: speculative radar cycle completed: %s", result)
        return result
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Scheduler: speculative radar cycle failed; main radar remains unaffected.")
        return {"status": "failed", "sent": 0}


async def scheduler():
    """Run the recurring SAS PRO orchestration loop."""
    # Lazy import avoids a module cycle: jobs keeps the compatibility export
    # while the scheduler owns the orchestration boundary.
    from .jobs import (
        expiry_cycle,
        evaluate_radar_outcomes,
        daily_radar_summary,
        weekly_radar_report,
        stock_radar_cycle,
    )

    _shutdown_requested.clear()
    logger.info("SAS PRO scheduler started.")
    await recover_interrupted_radar_runs()
    try:
        await asyncio.wait_for(_shutdown_requested.wait(), timeout=60)
    except asyncio.TimeoutError:
        pass
    if _shutdown_requested.is_set():
        logger.info("SAS PRO scheduler stopped during startup grace period.")
        return
    logger.info("SAS PRO initial scheduler grace period completed.")
    last_cleanup_at = None
    while True:
        cycle_started = utcnow()
        try:
            logger.info("Scheduler cycle started.")
            if settings.cleanup_enabled and (
                last_cleanup_at is None
                or (utcnow() - last_cleanup_at).total_seconds()
                >= max(1, int(settings.cleanup_interval_hours)) * 3600
            ):
                try:
                    cleanup_stats = await cleanup_old_data()
                    last_cleanup_at = utcnow()
                    logger.info("Scheduler: intelligent cleanup completed: %s", cleanup_stats)
                except Exception:
                    logger.exception("Scheduler: intelligent cleanup failed; continuing normally.")

            await expiry_cycle()
            logger.info("Scheduler: expiry cycle completed.")
            for job in (evaluate_radar_outcomes, daily_radar_summary):
                try:
                    await job()
                except Exception:
                    logger.exception("Scheduler: %s failed; continuing normally.", job.__name__)

            try:
                from .radar_forward_validation import evaluate_forward_validation
                forward_stats = await evaluate_forward_validation()
                logger.info("Radar forward validation: %s", forward_stats)
            except Exception:
                logger.exception("Radar forward validation failed; live radar continues.")

            try:
                learning_profile = await learn_radar_profile()
                logger.info(
                    "Radar self-learning: samples=%s win_rate=%.1f%% rvol_floor=%.2f change_floor=%.2f",
                    learning_profile.get("samples", 0),
                    float(learning_profile.get("win_rate", 0.0)) * 100,
                    float(learning_profile.get("rvol_floor", 0.50)),
                    float(learning_profile.get("change_floor", 0.0)),
                )
            except Exception:
                logger.exception("Radar self-learning cycle failed; keeping safe defaults.")

            logger.info("Scheduler: radar outcome evaluation completed.")
            await weekly_radar_report()
            await publish_market_brief()
            logger.info("Scheduler: market brief cycle completed.")

            # Newswire polling is independent of market session and must never block the stock radar.
            try:
                newswire_result = await publish_globenewswire_news()
                if newswire_result.get("sent"):
                    logger.info("GlobeNewswire published %s release(s).", newswire_result.get("news", 0))
            except Exception:
                logger.exception("GlobeNewswire polling failed; continuing with the market radar.")

            status = market_status()
            if status["holiday"] or status["session"] == "weekend":
                logger.info("Scheduler mode: holiday/weekend radar.")
                # ثلاث رسائل مستقلة: مؤشرات السوق، بيتكوين، وموجز الأخبار.
                # كل وظيفة لها مؤقتها الخاص لمنع التداخل والتكرار.
                await publish_holiday_radar()
                await publish_btc_holiday_update()
                await publish_holiday_news()
            else:
                logger.info("Scheduler mode: stock radar.")
                await stock_radar_cycle()

                # A radar cycle can fail internally without raising to this scheduler.
                # Inspect its persisted status and retry a bounded number of times so
                # transient provider/network failures do not stall the radar until the
                # next full scheduler interval.
                for retry_number in range(1, 3):
                    try:
                        async with SessionLocal() as db:
                            latest_run = (await db.execute(
                                select(RadarRun).order_by(RadarRun.started_at.desc()).limit(1)
                            )).scalars().first()
                            latest_status = latest_run.status if latest_run else None
                            latest_id = latest_run.id if latest_run else None
                        if latest_status != "failed":
                            break
                        logger.warning(
                            "RADAR_AUTO_RETRY scheduled attempt=%d/2 after failed run id=%s.",
                            retry_number, latest_id,
                        )
                        await asyncio.sleep(15 * retry_number)
                        await stock_radar_cycle()
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "RADAR_AUTO_RETRY attempt=%d/2 failed; scheduler will continue.",
                            retry_number,
                        )

                # The speculative radar has its own Finviz universe and delivery path.
                # Run it separately so a failure here cannot block the confirmed radar.
                await run_speculative_radar_cycle()

            await weekly_radar_report()
            logger.info(
                "Scheduler cycle completed in %.1fs.",
                (utcnow() - cycle_started).total_seconds(),
            )
        except Exception:
            logger.exception("Scheduler cycle failed.")

        if _shutdown_requested.is_set():
            logger.info("SAS PRO scheduler graceful shutdown: current cycle finished; exiting.")
            break

        configured_interval = max(1, int(settings.radar_interval_minutes))
        current_session = str((market_status() or {}).get("session") or "")
        # Keep the extended-session radar responsive too. Do not wait an hour
        # between after-hours/overnight scans; use the configured radar cadence.
        sleep_seconds = max(300, configured_interval * 60)

        try:
            next_status = market_status()
            if next_status.get("session") == "premarket":
                et = ZoneInfo("America/New_York")
                now_et = datetime.now(et)
                open_et = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
                until_open = (open_et - now_et).total_seconds()
                if until_open > 0:
                    sleep_seconds = min(sleep_seconds, max(1, int(until_open)))
        except Exception:
            logger.exception("Scheduler transition timing check failed.")

        logger.info("Scheduler sleeping for %.0fs before next cycle.", sleep_seconds)
        try:
            await asyncio.wait_for(_shutdown_requested.wait(), timeout=sleep_seconds)
        except asyncio.TimeoutError:
            pass
        if _shutdown_requested.is_set():
            logger.info("SAS PRO scheduler shutdown received while idle; exiting.")
            break
