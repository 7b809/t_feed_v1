from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/health")
def health(request: Request) -> dict:
    mongo = getattr(request.app.state, "mongo_service", None)
    mongo_ok: bool | None = None
    mongo_error = None
    if mongo is not None:
        try:
            mongo_ok = mongo.ping()
        except Exception:
            mongo_ok = False
            mongo_error = "MongoDB unavailable"

    instrument_store = getattr(request.app.state, "instrument_store", None)
    instrument_service = getattr(request.app.state, "instrument_master_service", None)
    instrument_count = instrument_store.count() if instrument_store is not None else 0
    instrument_status = instrument_service.status() if instrument_service is not None else {}

    catalog_ok = instrument_count > 0
    degraded = not catalog_ok or mongo_ok is False
    return {
        "status": "degraded" if degraded else "ok",
        "app": request.app.title,
        "dependencies": {
            "instrument_master": {
                "ok": catalog_ok,
                "instrument_count": instrument_count,
                "refresh_state": instrument_status.get("state", "unavailable"),
                "last_error": instrument_status.get("last_error"),
            },
            "mongodb": {
                "configured": mongo is not None,
                "ok": mongo_ok,
                "error": mongo_error,
            },
        },
        "instrument_master_job": instrument_status,
    }
