"""Asia/Kolkata weekday scheduler for daily readiness and NIFTY isolation."""
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from core.config import TIMEZONE
from core.logger import get_logger
from repositories.isolation_repository import record_event
from services.isolation_service import run_isolation_stage, run_ohlc_stage
from services.readiness_service import run_readiness_check
from datetime import datetime
from zoneinfo import ZoneInfo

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
                logger.error("Readiness failed; subsequent market-data jobs will still be guarded by their own prerequisites")
        else:
            result = function()
            logger.info("Scheduled job %s completed", name)
    except Exception as exc:
        logger.exception("Scheduled job %s failed", name)
        try:
            record_event(trading_date, f"{name}_failed", datetime.now(ZoneInfo(TIMEZONE)), {"error": str(exc)})
        except Exception:
            logger.exception("Could not persist scheduled job failure")

def start_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        return
    _scheduler = BackgroundScheduler(timezone=TIMEZONE, job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300})
    _scheduler.add_job(_job_wrapper, CronTrigger(day_of_week="mon-fri", hour=9, minute=0, second=0, timezone=TIMEZONE),
                       args=["daily_readiness", run_readiness_check], id="daily_readiness", replace_existing=True)
    _scheduler.add_job(_job_wrapper, CronTrigger(day_of_week="mon-fri", hour=9, minute=16, second=10, timezone=TIMEZONE),
                       args=["nifty_ohlc", run_ohlc_stage], id="nifty_ohlc", replace_existing=True)
    _scheduler.add_job(_job_wrapper, CronTrigger(day_of_week="mon-fri", hour=9, minute=18, second=10, timezone=TIMEZONE),
                       args=["nifty_isolation", run_isolation_stage], id="nifty_isolation", replace_existing=True)
    _scheduler.start()
    logger.info("Scheduler started: weekdays 09:00, 09:16:10 and 09:18:10 %s", TIMEZONE)

def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
