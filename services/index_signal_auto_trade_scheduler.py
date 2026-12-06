"""APScheduler lifecycle for daily NIFTY Supertrend auto-execution."""
from __future__ import annotations

from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from core.config import (
    INDEX_SIGNAL_AUTO_TRADE_DAYS,
    INDEX_SIGNAL_AUTO_TRADE_ENABLED,
    INDEX_SIGNAL_AUTO_TRADE_HOUR,
    INDEX_SIGNAL_AUTO_TRADE_MINUTE,
    INDEX_SIGNAL_AUTO_TRADE_SECOND,
    TIMEZONE,
)
from core.logger import get_logger
from core.telegram_notifier import notify_event
from services.index_signal_auto_trade_service import run_daily_index_signal_auto_trade
from services.late_session_options_service import run_late_session_options_report

logger = get_logger(__file__)
_scheduler: BackgroundScheduler | None = None


def _run_scheduled_task() -> None:
    """Run both reports independently; neither report can suppress the other."""
    try:
        result = run_daily_index_signal_auto_trade()
        logger.info(
            "Scheduled index Supertrend task ended | status=%s | date=%s",
            result.get("task_status"), result.get("trade_date"),
        )
    except Exception:
        # The second report must still run if the original workflow raises.
        logger.exception("Scheduled index Supertrend task raised unexpectedly")

    try:
        late_result = run_late_session_options_report()
        logger.info(
            "Scheduled late-session options report ended | status=%s | date=%s",
            late_result.get("status"), late_result.get("trade_date"),
        )
    except Exception:
        # Notification/evaluation failures are isolated from the original job.
        logger.exception("Scheduled late-session options report raised unexpectedly")


def start_index_signal_auto_trade_scheduler() -> BackgroundScheduler | None:
    """Start the opt-in weekday scheduler without making startup fragile."""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return _scheduler
    if not INDEX_SIGNAL_AUTO_TRADE_ENABLED:
        logger.info("Index Supertrend auto-trade scheduler disabled by configuration")
        return None
    try:
        tz = ZoneInfo(TIMEZONE)
        scheduler = BackgroundScheduler(timezone=tz)
        scheduler.add_job(
            _run_scheduled_task,
            CronTrigger(
                day_of_week=INDEX_SIGNAL_AUTO_TRADE_DAYS,
                hour=INDEX_SIGNAL_AUTO_TRADE_HOUR,
                minute=INDEX_SIGNAL_AUTO_TRADE_MINUTE,
                second=INDEX_SIGNAL_AUTO_TRADE_SECOND,
                timezone=tz,
            ),
            id="daily_index_supertrend_auto_trade",
            name="Daily NIFTY Supertrend Auto-Trade",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=10,
        )
        scheduler.start()
        _scheduler = scheduler
        logger.info(
            "Daily NIFTY Supertrend job scheduled | days=%s | %02d:%02d:%02d %s",
            INDEX_SIGNAL_AUTO_TRADE_DAYS,
            INDEX_SIGNAL_AUTO_TRADE_HOUR,
            INDEX_SIGNAL_AUTO_TRADE_MINUTE,
            INDEX_SIGNAL_AUTO_TRADE_SECOND,
            TIMEZONE,
        )
        notify_event(
            "NIFTY Supertrend auto-trade scheduler started",
            [
                f"Schedule: {INDEX_SIGNAL_AUTO_TRADE_DAYS} at "
                f"{INDEX_SIGNAL_AUTO_TRADE_HOUR:02d}:{INDEX_SIGNAL_AUTO_TRADE_MINUTE:02d}:"
                f"{INDEX_SIGNAL_AUTO_TRADE_SECOND:02d} {TIMEZONE}",
                "Order execution additionally requires TRADING_ENABLED=true.",
            ],
            "STARTUP",
        )
        return scheduler
    except Exception:
        logger.exception("Index Supertrend auto-trade scheduler could not initialise")
        notify_event(
            "Index Supertrend auto-trade scheduler failed",
            ["No scheduled option order will be submitted. Check application logs."],
            "ERROR",
        )
        _scheduler = None
        return None


def stop_index_signal_auto_trade_scheduler() -> None:
    """Stop the scheduler during FastAPI shutdown."""
    global _scheduler
    if _scheduler is not None:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            logger.exception("Could not stop index auto-trade scheduler cleanly")
        _scheduler = None


def get_index_signal_auto_trade_scheduler() -> BackgroundScheduler | None:
    """Expose the running scheduler for health checks and tests."""
    return _scheduler
