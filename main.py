# main.py
"""FastAPI entry point — scheduler, daily refresh, feed, isolation API.

Startup sequence (lifespan)
---------------------------
``TEST_FLAG`` and the deferred-startup cutoff control whether the
process runs the startup sequence immediately or goes idle:

    TEST_FLAG=true                 → run now (dev/testing)
    TEST_FLAG=false, now >= cutoff → run now
    TEST_FLAG=false, now <  cutoff → DEFER: stay idle, register a one-shot
                                      `deferred_startup` job at the cutoff,
                                      which then runs daily refresh
                                      → backfill in order.

Routes
------
GET  /health                                liveness probe
GET  /status                                scheduler + job info
GET  /startup-state                         deferred-startup diagnostics
POST /trigger/refresh?force=false|true      manual daily refresh

GET  /api/v1/isolation/current              persisted daily isolation record
GET  /api/v1/isolation/history              recent isolation history
POST /api/v1/isolation/trigger              manual isolation scan
POST /api/v1/isolation/backfill             manual startup backfill

GET  /api/v1/search/instrument              first match at a given strike
GET  /api/v1/search/instrument/all          all matches at a given strike
GET  /api/v1/search/instrument/atm          ATM lookup from NIFTY LTP
GET  /api/v1/search/instrument/raw          raw Upstox response

GET  /api/v1/logs                           list all log files
GET  /api/v1/logs/{category}/{filename}     tail of a given log file
GET  /api/v1/logs/{category}/{filename}/download
                                            raw file as text/plain attachment
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse

from api.routes.isolation import router as isolation_router
from api.routes.search import router as search_router
from api.routes.market_feed import router as market_feed_router, shutdown_websocket_feeds
from scheduler import start_scheduler
from jobs.daily_refresh import (
    run_daily_refresh,
    disconnect_feed,
    get_last_daily_refresh_date,
)
from jobs.isolation_scan import run_startup_backfill
from core.config import (
    TIMEZONE,
    TEST_FLAG,
    DEFERRED_STARTUP_HOUR,
    DEFERRED_STARTUP_MINUTE,
)
from core.logger import get_logger
from core.telegram_notifier import send_telegram_message
from services.isolated_archive_service import IsolatedArchiveService
from repositories.isolation_repository import IsolationRepository
from services.isolated_feed_manager import (
    start_isolated_feeds, get_isolated_feed_status, stop_isolated_feeds,
)
from services.isolated_pivot_manager import (
    get_isolated_pivot_status, start_isolated_pivot_capture,
    stop_isolated_pivot_capture,
)
from services.isolation_telegram_service import notify_runtime_event
from sandbox_services.supertrend_signal_service import get_sandbox_signal_status
from services.time_window_supertrend_service import get_time_window_supertrend_status
from services.log_file_service import (
    DEFAULT_TAIL_LINES,
    HARD_MAX_TAIL_LINES,
    list_log_files,
    read_log_file,
)

logger = get_logger(__file__)


_scheduler = None                       # populated in lifespan
_startup_mode: str = "unknown"          # "immediate" | "deferred" | "test"
_startup_cutoff_iso: str | None = None  # populated in deferred mode

# --------------------------------------------------------------------------- #
# Lifespan                                                                    #
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(app: FastAPI):
    global _scheduler, _startup_mode, _startup_cutoff_iso

    logger.info("Project starting…")

    # Mandatory runtime cleanup runs before daily refresh/backfill. This is
    # deliberately independent of the deferred market-startup gate.
    try:
        from services.daily_startup_cleanup_service import run_daily_startup_cleanup
        cleanup_result = run_daily_startup_cleanup()
        logger.info("Startup cleanup state: %s", cleanup_result.get("state"))
    except Exception:
        logger.exception("Daily startup cleanup failed; continuing with isolation startup")

    # ------------------------------------------------------------------ #
    # TEST_FLAG visibility line — printed exactly once, on every startup.
    # Grep for [TEST-FLAG] to instantly classify a run as test or prod.
    # ------------------------------------------------------------------ #
    if TEST_FLAG:
        logger.info(
            "[TEST-FLAG] TEST_FLAG=TRUE  → test mode is ON "
            "(startup will ignore the deferred cutoff and run immediately)"
        )
    else:
        logger.info(
            "[TEST-FLAG] TEST_FLAG=FALSE → production mode "
            "(deferred startup gate is active if now < cutoff)"
        )

    notify_runtime_event("ISOLATION SERVICE STARTING", "Environment initialising · Asia/Kolkata", "🚀")

    now = datetime.now(ZoneInfo(TIMEZONE))
    cutoff = now.replace(
        hour=DEFERRED_STARTUP_HOUR,
        minute=DEFERRED_STARTUP_MINUTE,
        second=0,
        microsecond=0,
    )
    should_defer = (not TEST_FLAG) and (now < cutoff)

    # ------------------------------------------------------------------ #
    # BRANCH A — Deferred startup
    # ------------------------------------------------------------------ #
    if should_defer:
        _startup_mode = "deferred"
        _startup_cutoff_iso = cutoff.isoformat()

        logger.warning(
            "[STARTUP-GATE] TEST_FLAG=false and now=%s < cutoff=%s. "
            "Going idle until cutoff. Startup sequence will run at %s.",
            now.strftime("%A %H:%M:%S"),
            cutoff.strftime("%H:%M:%S"),
            cutoff.strftime("%H:%M:%S"),
        )
        send_telegram_message(
            f"⏸ Deferred startup — idle until "
            f"{cutoff.strftime('%H:%M')} IST"
        )

        try:
            _scheduler = start_scheduler(deferred_until=cutoff)
            logger.info(
                "Scheduler running (deferred). Jobs: %s",
                [j.id for j in _scheduler.get_jobs()],
            )
        except Exception:
            logger.exception("Scheduler start failed.")
            _scheduler = None

    # ------------------------------------------------------------------ #
    # BRANCH B — Immediate startup
    # ------------------------------------------------------------------ #
    else:
        _startup_mode = "test" if TEST_FLAG else "immediate"

        if TEST_FLAG:
            logger.info(
                "[STARTUP-GATE] TEST_FLAG=true → running startup sequence "
                "immediately (now=%s).",
                now.strftime("%A %H:%M:%S"),
            )
        else:
            logger.info(
                "[STARTUP-GATE] now=%s >= cutoff=%s → running startup "
                "sequence immediately.",
                now.strftime("%A %H:%M:%S"),
                cutoff.strftime("%H:%M:%S"),
            )

        try:
            run_daily_refresh()
        except Exception:
            logger.exception("Initial daily refresh failed.")

        try:
            run_startup_backfill()
        except Exception:
            logger.exception("Startup backfill failed.")

        _restore_isolation_capture()

        try:
            _scheduler = start_scheduler()
            logger.info(
                "Scheduler running. Jobs: %s",
                [j.id for j in _scheduler.get_jobs()],
            )
        except Exception:
            logger.exception("Scheduler start failed.")
            _scheduler = None

    yield

    # ------------------------------------------------------------------ #
    # Shutdown
    # ------------------------------------------------------------------ #
    logger.info("Shutting down…")

    try:
        stop_isolated_pivot_capture()
    except Exception:
        logger.exception("Isolated pivot capture shutdown failed.")

    try:
        stop_isolated_feeds()
    except Exception:
        logger.exception("Isolated Supertrend feed shutdown failed.")

    try:
        shutdown_websocket_feeds()
    except Exception:
        logger.exception("External WebSocket feed shutdown failed.")

    try:
        disconnect_feed()
    except Exception:
        logger.exception("Feed disconnect failed during shutdown.")

    if _scheduler is not None:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            logger.exception("Scheduler shutdown failed.")

    notify_runtime_event("ISOLATION SERVICE STOPPED", "Application shutdown completed.", "🛑")

# --------------------------------------------------------------------------- #
# App                                                                         #
# --------------------------------------------------------------------------- #
app = FastAPI(
    title="Instrument Isolation Service",
    description=(
        "OR-level auto-compute, Upstox feed, index-isolation pipeline "
        "with NIFTY-trend bias, deferred startup gate, startup backfill, "
        "isolation API, instrument search API, log inspection API, and "
        "Telegram isolation notifications and multi-interval Supertrend capture."
    ),
    version="0.7.1",
    lifespan=lifespan,
)

app.include_router(isolation_router)
app.include_router(search_router)
app.include_router(market_feed_router)

# --------------------------------------------------------------------------- #
# Health / status                                                             #
# --------------------------------------------------------------------------- #
@app.get("/health")
def health():
    return {
        "status": "ok",
        "isolated_feeds": get_isolated_feed_status(),
    }


def _validate_restoration_record(record: dict) -> None:
    """Fail closed unless both legs describe the same valid NIFTY option pair."""
    primary = record or {}
    opposite = primary.get("opposite_leg") or {}
    if not primary.get("instrument_key") or not opposite.get("instrument_key"):
        raise ValueError("Active isolation is missing the primary or opposite instrument key")

    primary_type = str(primary.get("option_type") or "").upper()
    opposite_type = str(opposite.get("option_type") or "").upper()
    if primary_type not in {"CE", "PE"} or opposite_type not in {"CE", "PE"}:
        raise ValueError("Active isolation has invalid option types")
    if primary_type == opposite_type:
        raise ValueError("Primary and opposite legs must have opposite CE/PE types")

    primary_expiry = str(primary.get("expiry") or "")
    opposite_expiry = str(opposite.get("expiry") or "")
    if not primary_expiry or primary_expiry != opposite_expiry:
        raise ValueError("Primary and opposite legs must have the same non-empty expiry")

    try:
        if float(primary.get("strike")) != float(opposite.get("strike")):
            raise ValueError("Primary and opposite legs must have the same strike")
    except (TypeError, ValueError) as exc:
        raise ValueError("Active isolation has a missing or invalid strike") from exc

    primary_underlying = str(primary.get("underlying") or primary.get("name") or "NIFTY").upper()
    opposite_underlying = str(opposite.get("underlying") or opposite.get("name") or "NIFTY").upper()
    if primary_underlying != "NIFTY" or opposite_underlying != "NIFTY":
        raise ValueError("Restoration pair must contain NIFTY option contracts")


def _restore_isolation_capture() -> None:
    """Restore today's capture from MongoDB, reconciling stale singleton/archive state."""
    today = datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()
    try:
        repository = IsolationRepository()
        record = repository.get_restoration_record(today)
        source = "mongodb_history" if record and record.get("_id") != "instrument_isolation" else "mongodb_current"

        if record:
            if record.get("trade_date_ist") != today or record.get("status", "ACTIVE") != "ACTIVE":
                logger.info("[ISOLATION-RESTORE] No active MongoDB isolation for %s", today)
                return

            _validate_restoration_record(record)

            # Reconcile the canonical current document even when the selected
            # corrected record came from an event-specific history _id.
            repository.upsert_current(record)

            # MongoDB is authoritative. Always rewrite the local archive from
            # the selected record so an older JSON snapshot cannot win later.
            archive_path = IsolatedArchiveService().save_isolation(record)
            logger.info(
                "[ISOLATION-RESTORE] source=%s trade_date=%s isolation_id=%s "
                "primary=%s opposite=%s expiry=%s archive=%s",
                source, today, record.get("isolation_id"),
                record.get("instrument_key"),
                (record.get("opposite_leg") or {}).get("instrument_key"),
                record.get("expiry"), archive_path,
            )
        else:
            # Local archive is a last-resort recovery source only. It never
            # overrides an available MongoDB current/history record.
            archive = IsolatedArchiveService().load_current()
            record = (archive or {}).get("source_record") or {}
            if not record:
                logger.info("[ISOLATION-RESTORE] No isolation found in MongoDB or today's archive")
                return
            if record.get("trade_date_ist") != today or record.get("status", "ACTIVE") != "ACTIVE":
                logger.info("[ISOLATION-RESTORE] Local archive is not an active record for %s", today)
                return
            _validate_restoration_record(record)
            source = "local_archive_fallback"
            logger.warning(
                "[ISOLATION-RESTORE] MongoDB record unavailable; using local archive fallback "
                "isolation_id=%s", record.get("isolation_id"),
            )

        start_isolated_feeds(record)
        try:
            from core.token_service import fetch_access_token
            start_isolated_pivot_capture(record, fetch_access_token())
        except Exception:
            logger.exception("Could not restore isolated pivot capture")

        # Scheduling workers is not proof that WebSockets received data.
        notify_runtime_event(
            "ISOLATION CAPTURE RESTORATION STARTED",
            f"source={source} · {record.get('trading_symbol') or record.get('instrument_key')} "
            f"· opposite={(record.get('opposite_leg') or {}).get('trading_symbol') or (record.get('opposite_leg') or {}).get('instrument_key')} "
            f"· expiry={record.get('expiry')} · awaiting live feed data.",
            "🔄",
        )
    except Exception:
        logger.exception("Could not restore today's isolation feed capture")

@app.get("/status")
def status():
    jobs = []
    if _scheduler is not None:
        for job in _scheduler.get_jobs():
            jobs.append(
                {
                    "id": job.id,
                    "name": job.name,
                    "next_run": str(job.next_run_time),
                }
            )
    return {
        "scheduler_running": _scheduler is not None,
        "jobs": jobs,
        "isolated_feeds": get_isolated_feed_status(),
        "isolated_pivots": get_isolated_pivot_status(),
        "sandbox_signals": get_sandbox_signal_status(),
        "time_window_supertrend": get_time_window_supertrend_status(),
    }

@app.get("/startup-state")
def startup_state():
    """Report startup gate state — useful during deferred mode."""
    return {
        "startup_mode": _startup_mode,   # "immediate" | "deferred" | "test"
        "test_flag": TEST_FLAG,
        "deferred_cutoff_hour": DEFERRED_STARTUP_HOUR,
        "deferred_cutoff_minute": DEFERRED_STARTUP_MINUTE,
        "deferred_cutoff_iso": _startup_cutoff_iso,
        "last_daily_refresh_date": get_last_daily_refresh_date(),
    }

# --------------------------------------------------------------------------- #
# Manual daily refresh                                                        #
# --------------------------------------------------------------------------- #
@app.post("/trigger/refresh")
def trigger_refresh(
    force: bool = Query(
        False,
        description=(
            "When true, bypass the per-day idempotency guard. Useful for "
            "testing even after today's scheduled refresh already ran."
        ),
    ),
):
    try:
        run_daily_refresh(force=force)
        return {
            "status": "ok",
            "message": "Daily refresh executed.",
            "forced": force,
        }
    except Exception as exc:
        logger.exception("Manual refresh failed.")
        raise HTTPException(status_code=500, detail=str(exc))

# --------------------------------------------------------------------------- #
# Log inspection                                                              #
# --------------------------------------------------------------------------- #
@app.get("/api/v1/logs")
def api_list_logs():
    try:
        files = list_log_files()
    except Exception as exc:
        logger.exception("Failed to list log files.")
        raise HTTPException(status_code=500, detail=str(exc))
    return {"count": len(files), "files": files}
 
@app.get("/api/v1/logs/{category}/{filename}")
def api_get_log(
    category: str,
    filename: str,
    lines: int = Query(DEFAULT_TAIL_LINES, ge=1, le=HARD_MAX_TAIL_LINES),
    raw: bool = Query(False),
):
    try:
        return read_log_file(category, filename, lines=lines, raw=raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"Log file '{category}/{filename}' not found.",
        )
    except OSError as exc:
        logger.exception("Failed to read log file %s/%s", category, filename)
        raise HTTPException(status_code=500, detail=str(exc))

@app.get(
    "/api/v1/logs/{category}/{filename}/download",
    response_class=PlainTextResponse,
)
def api_download_log(category: str, filename: str):
    try:
        payload = read_log_file(category, filename, lines=1, raw=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"Log file '{category}/{filename}' not found.",
        )
    except OSError as exc:
        logger.exception("Failed to download log file %s/%s", category, filename)
        raise HTTPException(status_code=500, detail=str(exc))

    return PlainTextResponse(
        payload["raw_content"],
        media_type="text/plain",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        },
    ) 