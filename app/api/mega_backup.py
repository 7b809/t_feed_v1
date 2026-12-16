"""MEGA backup status, history and protected manual trigger endpoints."""
from __future__ import annotations

import hmac
from datetime import date, datetime
from fastapi import APIRouter, Header, HTTPException, Query, Request, status

from app.config import settings

router = APIRouter(prefix="/api/v1/backups/mega", tags=["mega-backup"])


def _authorize(x_api_key: str | None) -> None:
    if settings.api_key and (
        not x_api_key or not hmac.compare_digest(x_api_key, settings.api_key)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
        )


def _json_safe(document):
    if not document:
        return None
    result = dict(document)
    result.pop("_id", None)
    for key, value in list(result.items()):
        if isinstance(value, (datetime, date)):
            result[key] = value.isoformat()
        elif not isinstance(value, (str, int, float, bool, type(None), list, dict)):
            result[key] = str(value)
    return result


@router.get("/status")
def mega_backup_status(request: Request):
    scheduler_service = getattr(request.app.state, "scheduler_service", None)
    scheduler = getattr(scheduler_service, "scheduler", None)
    job = scheduler.get_job("ema-project-daily-mega-backup") if scheduler else None
    backup_service = getattr(request.app.state, "mega_backup_service", None)
    return {
        "enabled": settings.mega_backup_enabled,
        "service_ready": backup_service is not None,
        "credentials_configured": bool(settings.mega_email and settings.mega_password),
        "schedule": {
            "days": settings.mega_backup_weekdays,
            "time": f"{settings.mega_backup_hour:02d}:{settings.mega_backup_minute:02d}",
            "timezone": settings.schedule_timezone,
            "next_run": job.next_run_time.isoformat() if job and job.next_run_time else None,
        },
        "source": str(PROJECT_ROOT_DATA),
        "excluded": ["data/instrument_keys/"],
        "mega_folder": settings.mega_backup_folder,
        "retention": settings.mega_backup_retention,
        "staging": str(settings._resolve(settings.mega_backup_staging_dir)),
        "scheduler_running": bool(scheduler and scheduler.running),
    }


@router.get("/history")
def mega_backup_history(
    request: Request,
    limit: int = Query(default=30, ge=1, le=365),
):
    mongo = getattr(request.app.state, "mongo_service", None)
    if mongo is None:
        raise HTTPException(status_code=503, detail="MongoDB is not configured; backup history is unavailable")
    try:
        collection = mongo.client[settings.mongo_database][settings.mega_backup_collection]
        documents = collection.find({}).sort("_id", -1).limit(limit)
        backups = [_json_safe(item) for item in documents]
        return {"count": len(backups), "backups": backups}
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Could not read MEGA backup history: {type(exc).__name__}",
        ) from exc


@router.post("/run")
def run_mega_backup_now(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    _authorize(x_api_key)
    backup_service = getattr(request.app.state, "mega_backup_service", None)
    if backup_service is None:
        raise HTTPException(
            status_code=503,
            detail="MEGA backup service is unavailable. Check MEGA_BACKUP_ENABLED and credentials.",
        )
    result = backup_service.run_backup(reason="manual")
    if result.get("status") == "skipped":
        raise HTTPException(status_code=409, detail=result)
    if result.get("status") != "uploaded":
        raise HTTPException(status_code=502, detail=result)
    return result


# Kept as a module-level constant to make the status response independent of
# the process working directory.
from app.config import PROJECT_ROOT
PROJECT_ROOT_DATA = PROJECT_ROOT / "data"
