"""Daily infrastructure readiness checks."""
from datetime import datetime
from zoneinfo import ZoneInfo
from core.config import TIMEZONE
from core.logger import get_logger
from core.mongo_client import get_mongo_db
from core.token_service import fetch_access_token, validate_access_token
from repositories.isolation_repository import record_event, update_daily
from services.telegram_service import TelegramService

logger = get_logger(__name__)

def run_readiness_check() -> dict:
    now = datetime.now(ZoneInfo(TIMEZONE))
    trading_date = now.date().isoformat()
    checks = {"mongodb": False, "upstox_token": False, "telegram": False}
    telegram = None
    try:
        get_mongo_db().command("ping")
        checks["mongodb"] = True
    except Exception:
        logger.exception("Readiness check: MongoDB failed")
    try:
        token = fetch_access_token()
        checks["upstox_token"] = validate_access_token(token)
    except Exception:
        logger.exception("Readiness check: Upstox token unavailable")
    try:
        telegram = TelegramService()
        telegram.validate()
        checks["telegram"] = True
    except Exception:
        logger.exception("Readiness check: Telegram validation failed")
    ready = all(checks.values())
    timestamp = now.strftime("%d %B %Y · %H:%M:%S IST")
    if telegram is not None:
        try:
            telegram.send_readiness(checks, ready, timestamp)
        except Exception:
            logger.exception("Could not send readiness notification")
            ready = False
            checks["telegram_notification"] = False
    update_daily(trading_date, {
        "readiness": {"checked_at": now, "checks": checks, "ready": ready},
        "workflow_status": "ready" if ready else "not_ready",
    }, now)
    record_event(trading_date, "daily_readiness_checked", now, {"checks": checks, "ready": ready})
    logger.info("Daily readiness result: %s; checks=%s", "READY" if ready else "NOT_READY", checks)
    return {"ready": ready, "checks": checks, "checked_at": now}
