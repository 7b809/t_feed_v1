"""Manual refresh/status endpoints for the Upstox instrument master."""
import hmac

from fastapi import APIRouter, Header, HTTPException, Request, status

from app.config import settings
from app.services.upstox_instrument_master_service import (
    InstrumentMasterRefreshError,
    RefreshConflict,
)

router = APIRouter(prefix="/api/v1/jobs/instrument-master", tags=["instrument-master"])


def _authorize(x_api_key: str | None) -> None:
    if settings.api_key and (
        not x_api_key or not hmac.compare_digest(x_api_key, settings.api_key)
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid or missing API key")


@router.get("/status")
def get_status(request: Request):
    service = getattr(request.app.state, "instrument_master_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Instrument-master service is unavailable")
    return service.status()


@router.post("/hard-refresh")
def hard_refresh(request: Request,
                 x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    _authorize(x_api_key)
    service = getattr(request.app.state, "instrument_master_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Instrument-master service is unavailable")
    try:
        return service.refresh("manual")
    except RefreshConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InstrumentMasterRefreshError as exc:
        raise HTTPException(status_code=503,
                            detail={"message": "Instrument-master refresh failed",
                                    "error": str(exc)}) from exc
