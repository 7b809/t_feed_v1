# api/routes/isolation.py
"""Isolation API: current, history, manual scan trigger and backfill trigger."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from core.config import TIMEZONE
from core.mongo_client import get_mongo_db
from repositories.isolation_repository import IsolationRepository
from core.token_service import fetch_access_token
from jobs.daily_refresh import get_feed_service
from jobs.isolation_scan import (
    get_isolation_service, run_startup_backfill,
)

router = APIRouter(prefix="/api/v1/isolation", tags=["isolation"])


# --------------------------------------------------------------------------- #
# Production isolation API                                                    #
# --------------------------------------------------------------------------- #
@router.get("/current")
def get_current_isolation():
    try:
        today = datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()
        repository = IsolationRepository()
        doc = repository.get_restoration_record(today) or repository.get_current()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    if not doc:
        raise HTTPException(status_code=404, detail="No isolation recorded yet")
    doc["_id"] = str(doc["_id"])
    return doc


@router.get("/history")
def get_isolation_history(limit: int = Query(20, ge=1, le=200)):
    from repositories.isolation_repository import IsolationRepository
    try:
        repo = IsolationRepository()
        items = repo.list_history(limit=limit)
        for item in items:
            item["_id"] = str(item["_id"])
        return {"count": len(items), "items": items}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


class TriggerIsolationBody(BaseModel):
    force: bool = False


@router.post("/trigger")
def trigger_isolation(body: TriggerIsolationBody = TriggerIsolationBody()):
    feed = get_feed_service()
    if not feed:
        raise HTTPException(status_code=503, detail="Feed not connected")
    try:
        token = fetch_access_token()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Token fetch failed: {exc}")
    try:
        service = get_isolation_service(token)
        record = service.scan_once(feed)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    if not record:
        return {"status": "no_isolation",
                "message": "No new touch or isolation already exists."}
    record.pop("_id", None)
    return {"status": "ok", "record": record}


@router.post("/backfill")
def trigger_backfill():
    """Manually run the startup backfill (reconstruct missed isolation).

    Idempotent — no-op if today's isolation already exists.
    """
    try:
        run_startup_backfill()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    today = datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()
    repository = IsolationRepository()
    doc = repository.get_restoration_record(today) or repository.get_current()
    if not doc:
        return {"status": "no_isolation",
                "message": "Backfill found no touch, or nothing to reconstruct."}
    doc["_id"] = str(doc["_id"])
    return {
        "status": "ok",
        "message": "Backfill executed",
        "backfilled": bool(doc.get("isolation_backfilled")),
        "record": doc,
    }
