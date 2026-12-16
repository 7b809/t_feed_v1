# app/main.py

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from app.api.health import router as health_router
from app.api.levels import router as levels_router
from app.api.instrument_master import router as instrument_master_router
from app.api.supertrend import router as supertrend_router
from app.api.xm_tradeedgepro import router as xm_tradeedgepro_router
from app.api.mega_backup import router as mega_backup_router
from app.config import PROJECT_ROOT, settings
from app.logging_config import configure_logging
from app.scheduler.scheduler_service import SchedulerService
from app.services.cleanup_service import clear_data_directory, cleanup_configured_dirs
from app.services.feed_broadcaster import FeedBroadcaster
from app.services.instrument_store import InstrumentStore
from app.services.levels_service import LevelsService
from app.services.levels_state_store import LevelsStateStore
from app.services.upstox_instrument_master_service import UpstoxInstrumentMasterService
from app.services.mongodb_service import MongoDocumentService
from app.services.mega_backup_service import DailyMegaBackupService
from app.services.project_info_service import ProjectInfoService
from app.services.supertrend_feed_service import SupertrendFeedService
from app.services.supertrend_state_store import SupertrendStateStore
from app.services.state_data_migration import migrate_legacy_state_data
from app.services.xm_tradeedgepro_feed_service import XmTradeEdgeProFeedService
from app.services.xm_tradeedgepro_state_store import XmTradeEdgeProStateStore
from app.services.xm_tradeedgepro_advanced_service import XmTradeEdgeProAdvancedService
from app.services.nifty_option_chain_service import NiftyOptionChainService
from app.services.telegram_service import ProjectNotifier
from app.services.upstox_client_service import UpstoxService

configure_logging(
    settings.logs_path,
)
logger = logging.getLogger(__name__)

@contextmanager
def startup_step(number: int, total: int, title: str):
    """Log a numbered startup step, its duration, and any full exception."""
    started = asyncio.get_running_loop().time()
    logger.info("STARTUP STEP %02d/%02d STARTED | %s", number, total, title)
    try:
        yield
    except Exception:
        elapsed = asyncio.get_running_loop().time() - started
        logger.exception(
            "STARTUP STEP %02d/%02d FAILED | %s | elapsed=%.2fs",
            number, total, title, elapsed,
        )
        raise
    else:
        elapsed = asyncio.get_running_loop().time() - started
        logger.info(
            "STARTUP STEP %02d/%02d COMPLETED | %s | elapsed=%.2fs",
            number, total, title, elapsed,
        )

TEMPLATES_DIR = PROJECT_ROOT / "templates"
template_engine = Jinja2Templates(directory=str(TEMPLATES_DIR))

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Application startup initialization started")
    # Mandatory lifecycle invariant: runtime data/ starts empty on every launch.
    # Fail startup rather than run against a partially-cleared state directory.
    with startup_step(1, 10, "Clear runtime data directory and configured temporary paths"):
        clear_data_directory(phase="startup")
        cleanup_configured_dirs(settings, phase="startup")
    mongo = None
    scheduler = None
    levels_service = None
    supertrend_service = None
    xm_tradeedgepro_service = None
    option_chain_service = None
    mega_backup_service = None
    notifier = ProjectNotifier(settings)
    app.state.notifier = notifier
    try:
        # Copy legacy indicator snapshots before initializing the new data/ stores.
        # The old tree is retained as a rollback backup.
        with startup_step(2, 10, "Migrate legacy state and prepare XM-TradeEdgePro index directories"):
            migrate_legacy_state_data(PROJECT_ROOT / "storage", settings.pivot_levels_path, settings.supertrend_state_path)
            XmTradeEdgeProStateStore(settings).ensure_index_directories()

        # Preserve the last known-good instrument catalog across restarts.
        with startup_step(3, 10, "Initialize instrument store and Upstox instrument-master service"):
            instruments = InstrumentStore(
                settings.instruments_file,
                search_enabled=settings.instrument_search_enabled,
                search_api_url=settings.instrument_search_api_url,
                search_api_key=settings.instrument_search_api_key,
                search_timeout_seconds=settings.instrument_search_timeout_seconds,
                search_cache_ttl_seconds=settings.instrument_search_cache_ttl_seconds,
                search_negative_cache_ttl_seconds=settings.instrument_search_negative_cache_ttl_seconds,
            )
            instrument_master_service = UpstoxInstrumentMasterService(settings, instruments, notifier=notifier)
            app.state.instrument_master_service = instrument_master_service

        with startup_step(4, 10, "Refresh, validate, publish and load the Upstox instrument master"):
            if settings.refresh_on_startup:
                logger.info("Startup Upstox instrument-master refresh starting")
                try:
                    await asyncio.to_thread(_startup_refresh, instrument_master_service)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Startup instrument-master refresh failed; retaining previous catalog")
                    await asyncio.to_thread(notifier.notify_exception,
                        where="lifespan.instrument_master_startup_refresh", exc=exc)
            app.state.instrument_store = instruments
            logger.info("Instrument lookup ready count=%d directory=%s",
                        instruments.count(), settings.instruments_file)

        with startup_step(5, 10, "Initialize optional MongoDB and application services"):
            # MongoDB is optional and is used only for Pivot Levels persistence.
            project_info = None
            if settings.mongo_url:
                mongo = MongoDocumentService(settings)
                app.state.mongo_service = mongo
                project_info = ProjectInfoService(settings, mongo.client)
                app.state.project_info_service = project_info
            else:
                logger.warning("MONGO_URL not configured; Pivot Levels DB persistence is disabled")

            # MEGA backup is optional: missing credentials never block app startup.
            if settings.mega_backup_enabled:
                if settings.mega_email and settings.mega_password:
                    state_collection = (
                        mongo.client[settings.mongo_database][settings.mega_backup_collection]
                        if mongo is not None else None
                    )
                    mega_backup_service = DailyMegaBackupService(
                        data_dir=PROJECT_ROOT / "data",
                        staging_dir=settings._resolve(settings.mega_backup_staging_dir),
                        app_name=settings.app_name,
                        mega_email=settings.mega_email,
                        mega_password=settings.mega_password,
                        mega_folder=settings.mega_backup_folder,
                        retention=settings.mega_backup_retention,
                        state_collection=state_collection,
                        telegram_sender=notifier.telegram.send,
                    )
                    app.state.mega_backup_service = mega_backup_service
                    if mongo is None:
                        logger.warning("MEGA backup enabled without MONGO_URL; backup status history will be log-only")
                else:
                    logger.warning("MEGA backup enabled but MEGA_EMAIL/MEGA_PASSWORD are not configured; scheduler will not be added")
            else:
                logger.info("MEGA backup disabled by MEGA_BACKUP_ENABLED=false")

        with startup_step(6, 10, "Construct feed, indicator, option-chain and state services"):
            upstox = UpstoxService(settings)
            levels_store = LevelsStateStore(settings)
            levels_service = LevelsService(settings, upstox, levels_store,
                                           notifier=notifier, project_info=project_info)
            app.state.levels_service = levels_service
            broadcaster = FeedBroadcaster()
            app.state.feed_broadcaster = broadcaster

            supertrend_store = SupertrendStateStore(settings)
            supertrend_service = SupertrendFeedService(
                settings, broadcaster, instruments, upstox, supertrend_store)
            app.state.supertrend_feed_service = supertrend_service
            xm_state_store = XmTradeEdgeProStateStore(settings)
            xm_tradeedgepro_service = XmTradeEdgeProFeedService(
                settings, broadcaster, instruments, upstox, xm_state_store)
            app.state.xm_tradeedgepro_service = xm_tradeedgepro_service
            app.state.xm_tradeedgepro_advanced_service = XmTradeEdgeProAdvancedService(
                settings, instruments)
            option_chain_service = NiftyOptionChainService(
                settings, instruments, upstox, notifier=notifier)
            app.state.nifty_option_chain_service = option_chain_service

        with startup_step(7, 10, "Bootstrap XM-TradeEdgePro indexes"):
            try:
                await xm_tradeedgepro_service.bootstrap_indexes()
            except Exception as exc:  # noqa: BLE001
                logger.exception("XM-TradeEdgePro canonical index bootstrap failed; service will keep running")
                await asyncio.to_thread(notifier.notify_exception,
                    where="lifespan.xm_tradeedgepro_bootstrap", exc=exc)

        with startup_step(8, 10, "Bootstrap Supertrend state and feed"):
            try:
                await supertrend_service.bootstrap()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Supertrend bootstrap failed; service will keep running")
                await asyncio.to_thread(notifier.notify_exception,
                    where="lifespan.supertrend_bootstrap", exc=exc)

        with startup_step(9, 10, "Bootstrap Pivot Levels state"):
            try:
                await levels_service.bootstrap()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Levels bootstrap failed; service will keep running")
                await asyncio.to_thread(notifier.notify_exception,
                    where="lifespan.levels_bootstrap", exc=exc)

        with startup_step(10, 10, "Start scheduler and complete application startup"):
            scheduler = SchedulerService(
                settings, instrument_master_service, levels_service, option_chain_service,
                mega_backup_service=mega_backup_service,
            )
            scheduler.set_event_loop(asyncio.get_running_loop())
            app.state.scheduler_service = scheduler
            scheduler.start()
            await asyncio.to_thread(notifier.notify_startup,
                host=settings.app_host, port=settings.app_port,
                scheduler_enabled=settings.scheduler_enabled,
                refresh_on_startup=settings.refresh_on_startup, pid=os.getpid())
        logger.info("APPLICATION STARTUP COMPLETE | dashboard=http://127.0.0.1:%d/ | docs=http://127.0.0.1:%d/docs",
                    settings.app_port, settings.app_port)
        yield
    except Exception as exc:
        logger.exception("Lifespan failed")
        try:
            await asyncio.to_thread(notifier.notify_exception, where="lifespan", exc=exc)
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        logger.info("Application shutdown initiated")
        try:
            await asyncio.to_thread(notifier.notify_shutdown, reason="lifespan exit")
        except Exception:  # noqa: BLE001
            pass
        if supertrend_service is not None:
            try:
                await supertrend_service.shutdown()
            except Exception:
                logger.exception("Supertrend shutdown failed")
        if xm_tradeedgepro_service is not None:
            try:
                await xm_tradeedgepro_service.shutdown()
            except Exception:
                logger.exception("XM-TradeEdgePro shutdown failed")
        if scheduler is not None:
            try:
                scheduler.shutdown()
            except Exception:
                logger.exception("Scheduler shutdown failed")
        if mega_backup_service is not None:
            try:
                # Do not close Mongo/Telegram or clear data/ while a manual
                # backup request is still reading the live runtime data tree.
                await asyncio.to_thread(mega_backup_service.wait_for_idle)
            except Exception:
                logger.exception("Could not wait for MEGA backup to finish during shutdown")
        if mongo is not None:
            try:
                mongo.close()
            except Exception:
                logger.exception("MongoDB close failed during shutdown")
        try:
            notifier.close()
        except Exception:
            logger.exception("Notifier close failed during shutdown")
        finally:
            # Always attempt cleanup, even if a service failed to stop cleanly.
            try:
                clear_data_directory(phase="shutdown")
            except Exception:
                logger.exception("Mandatory runtime data cleanup failed during shutdown")
            cleanup_configured_dirs(settings, phase="shutdown")
            logger.info("Application shutdown complete")


def _startup_refresh(service: UpstoxInstrumentMasterService) -> None:
    service.refresh("startup")

app = FastAPI(title=settings.app_name, version="1.6.0", lifespan=lifespan)
app.include_router(health_router)
app.include_router(instrument_master_router)
app.include_router(supertrend_router)
app.include_router(xm_tradeedgepro_router)
app.include_router(levels_router)
app.include_router(mega_backup_router)

@app.get("/", include_in_schema=False)
def dashboard():
    html_path = TEMPLATES_DIR / "index.html"
    if not html_path.exists():
        return JSONResponse(
            status_code=500,
            content={
                "error": "dashboard template missing",
                "path": str(html_path),
            },
        )
    return FileResponse(
        html_path,
        media_type="text/html",
        content_disposition_type="inline",
        headers={"Cache-Control": "no-store"},
    )

@app.get("/xm-tradeedgepro", include_in_schema=False)
def xm_tradeedgepro_dashboard(request: Request):
    """Render the Advanced XM-TradeEdgePro polling dashboard."""
    html_path = TEMPLATES_DIR / "xm_tradeedgepro.html"
    if not html_path.exists():
        return JSONResponse(
            status_code=500,
            content={"error": "XM-TradeEdgePro dashboard template missing"},
        )
    return template_engine.TemplateResponse(
        request=request,
        name="xm_tradeedgepro.html",
        context={},
        headers={"Cache-Control": "no-store"},
    )

@app.get("/api/v1/info")
def info():
    return {
        "app": settings.app_name,
        "scope": (
            "Job 1: Upstox official gzip instrument master -> grouped JSON catalog | "
            "Pivot Levels: first-candle daily levels | "
            "Supertrend: multi-interval confirmed signals (today-only snapshots + live WebSockets) | "
            "XM-TradeEdgePro: confirmed signals (today-only snapshots + direct-instrument WebSockets) | "
            "NIFTY option chain: GIFT NIFTY anchored daily selection + today-only indicator snapshots"
        ),
        "docs": "/docs",
        "health": "/health",
        "dashboard": "/",
        "xm_tradeedgepro_dashboard": "/xm-tradeedgepro",
        "supertrend_status": "/api/v1/supertrend/status",
        "supertrend_ws": "/ws/supertrend/{instrument_key}",
        "xm_tradeedgepro_status": "/api/v1/xm-tradeedgepro/status",
        "xm_tradeedgepro_latest_batch": "/api/v1/xm-tradeedgepro/latest/batch",
        "xm_tradeedgepro_ws": "/ws/xm-tradeedgepro/{instrument_key}",
        "xm_tradeedgepro_multi_ws": "/ws/xm-tradeedgepro/multi",
        "levels_all": "/api/v1/levels",
        "levels_db": "/api/v1/levels/db",
        "levels_refresh": "/api/v1/levels/refresh",
    }

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    notifier: ProjectNotifier | None = getattr(request.app.state, "notifier", None)
    if notifier is not None:
        try:
            await asyncio.to_thread(
                notifier.notify_exception,
                where=f"{request.method} {request.url.path}",
                exc=exc,
                context=str(request.client.host) if request.client else None,
            )
        except Exception:  # noqa: BLE001
            pass
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )