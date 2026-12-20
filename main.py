"""Consumer Agent FastAPI entry point."""
from contextlib import asynccontextmanager
from fastapi import FastAPI
from api.routes.health import router as health_router
from api.routes.tradingview_webhooks import router as tradingview_webhook_router
from core.config import (APP_ENV, APP_NAME, PROJECT_ROOT, TIMEZONE, MEGA_ENABLED,
    MEGA_EMAIL, MEGA_PASSWORD, MEGA_BACKUP_ROOT, MEGA_BACKUP_RETENTION,
    MEGA_BACKUP_STAGING_DIR, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)
from core.logger import get_logger
from core.mongo_client import close_mongo_client
from scheduler import start_scheduler, stop_scheduler
from services.mega_backup_service import DailyMegaBackupService
from services.telegram_service import TelegramService
from services.websocket_feed_service import stop_websocket_feeds
from services.startup_recovery_service import run_startup_recovery

logger = get_logger(__name__)


def _build_mega_backup_service():
    if not MEGA_ENABLED:
        logger.info("MEGA backup disabled by MEGA_ENABLED=false")
        return None
    if not MEGA_EMAIL or not MEGA_PASSWORD:
        logger.warning("MEGA enabled but MEGA_EMAIL/MEGA_PASSWORD missing; backup schedule disabled")
        return None
    sender = None
    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        def sender(message: str) -> None:
            TelegramService().send_message(message)
    return DailyMegaBackupService(
        storage_dir=PROJECT_ROOT / "storage",
        staging_dir=MEGA_BACKUP_STAGING_DIR,
        app_name=APP_NAME,
        mega_email=MEGA_EMAIL,
        mega_password=MEGA_PASSWORD,
        mega_backup_root=MEGA_BACKUP_ROOT,
        retention=MEGA_BACKUP_RETENTION,
        timezone_name=TIMEZONE,
        telegram_sender=sender,
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting %s (%s)", APP_NAME, APP_ENV)
    mega_backup_service = _build_mega_backup_service()
    # Recover before starting cron jobs to avoid racing a due scheduled stage at startup.
    try:
        recovery = run_startup_recovery()
        logger.info("Startup trading workflow recovery result: %s", recovery)
    except Exception:
        # Recovery failures must be visible, but must not prevent health/API startup.
        logger.exception("Startup trading workflow recovery failed; scheduled jobs remain active")
    start_scheduler(mega_backup_service=mega_backup_service)
    try:
        yield
    finally:
        stop_scheduler()
        if mega_backup_service is not None:
            mega_backup_service.wait_for_idle()
        stop_websocket_feeds()
        close_mongo_client()
        logger.info("%s stopped", APP_NAME)


app = FastAPI(title=APP_NAME, version="0.5.0", lifespan=lifespan)
app.include_router(health_router)
app.include_router(tradingview_webhook_router)


@app.get("/", tags=["system"])
async def root() -> dict[str, str]:
    return {"application": APP_NAME, "status": "running", "environment": APP_ENV}
