"""Asia/Kolkata weekday scheduler for trading workflows and MEGA backups."""
from datetime import datetime
from zoneinfo import ZoneInfo
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from core.config import (TIMEZONE, CANDLE_FETCH_SECOND, MEGA_ENABLED, MEGA_BACKUP_HOUR,
    MEGA_BACKUP_MINUTE, MEGA_BACKUP_WEEKDAYS, MEGA_BACKUP_ROOT, MEGA_BACKUP_RETENTION)
from core.logger import get_logger
from repositories.isolation_repository import record_event
from services.isolation_service import run_isolation_stage, run_ohlc_stage
from services.candle_collection_service import run_candles_stage, backfill_today_candles
from services.readiness_service import run_readiness_check

logger = get_logger(__name__)
_scheduler = None


def _job_wrapper(name: str, function) -> None:
    now = datetime.now(ZoneInfo(TIMEZONE))
    trading_date = now.date().isoformat()
    try:
        if name == "daily_readiness":
            result = function()
            record_event(trading_date, name, now, result)
            if not result["ready"]:
                logger.error("Readiness failed; market-data jobs remain guarded by prerequisites")
        else:
            result = function()
            logger.info("Scheduled job %s completed: %s", name, result)
            # If isolation runs at its regular time (rather than startup catch-up),
            # backfill all completed minutes since market open before minute polling continues.
            if name == "nifty_isolation":
                backfill_result = backfill_today_candles()
                logger.info("Post-isolation minute candle backfill: %s", backfill_result)
    except Exception as exc:
        logger.exception("Scheduled job %s failed", name)
        try:
            record_event(trading_date, f"{name}_failed", datetime.now(ZoneInfo(TIMEZONE)), {"error": str(exc)})
        except Exception:
            logger.exception("Could not persist scheduled job failure")


def start_scheduler(mega_backup_service=None) -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        return
    _scheduler = BackgroundScheduler(
        timezone=TIMEZONE,
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
    )
    jobs = [
        ("daily_readiness", CronTrigger(day_of_week="mon-fri", hour=9, minute=0, second=0, timezone=TIMEZONE), run_readiness_check),
        ("nifty_ohlc", CronTrigger(day_of_week="mon-fri", hour=9, minute=16, second=10, timezone=TIMEZONE), run_ohlc_stage),
        ("nifty_isolation", CronTrigger(day_of_week="mon-fri", hour=9, minute=18, second=10, timezone=TIMEZONE), run_isolation_stage),
        ("minute_candles", CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*", second=CANDLE_FETCH_SECOND, timezone=TIMEZONE), run_candles_stage),
    ]
    for job_id, trigger, function in jobs:
        _scheduler.add_job(_job_wrapper, trigger, args=[job_id, function], id=job_id, replace_existing=True)
    if MEGA_ENABLED and mega_backup_service is not None:
        trigger = CronTrigger(day_of_week=MEGA_BACKUP_WEEKDAYS, hour=MEGA_BACKUP_HOUR,
            minute=MEGA_BACKUP_MINUTE, second=0, timezone=TIMEZONE)
        callback = lambda: mega_backup_service.run_backup(reason="scheduled")
        _scheduler.add_job(_job_wrapper, trigger, args=["mega_daily_backup", callback],
            id="mega_daily_backup", replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=3600)
        logger.info("MEGA backup scheduled weekdays=%s time=%02d:%02d timezone=%s root=%s retention=%d",
            MEGA_BACKUP_WEEKDAYS, MEGA_BACKUP_HOUR, MEGA_BACKUP_MINUTE,
            TIMEZONE, MEGA_BACKUP_ROOT, MEGA_BACKUP_RETENTION)
    elif MEGA_ENABLED:
        logger.warning("MEGA enabled but credentials/service unavailable; backup job not registered")
    _scheduler.start()
    logger.info("Scheduler started: weekday readiness, isolation, minute OHLC and optional MEGA backup")


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
