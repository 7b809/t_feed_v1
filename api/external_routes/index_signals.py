"""Header-authenticated external routes for index spot and ATM CE/PE signals."""
from __future__ import annotations
from fastapi import APIRouter, Depends, HTTPException
from core.index_signal_auth import require_index_signal_api_key
from core.logger import get_logger
from models.index_signal_models import IndexSignalRequest
from services.index_quote_service import get_index_spot_quote
from services.index_service_errors import IndexSignalServiceError
from services.index_supertrend_service import get_index_ce_pe_supertrend

logger = get_logger(__file__)
router = APIRouter(
    prefix="/api/external/v1/index",
    tags=["external-index-market-data"],
    dependencies=[Depends(require_index_signal_api_key)],
)

def _service_error(exc: IndexSignalServiceError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"error": str(exc), "step": exc.step, **exc.details})

@router.post("/spot")
def external_index_spot(body: IndexSignalRequest):
    """Fetch the latest spot quote; authenticate only with X-API-Key header."""
    try:
        return get_index_spot_quote(body.underlying_key)
    except IndexSignalServiceError as exc:
        raise _service_error(exc) from None
    except Exception:
        logger.exception("Unexpected external index-spot route failure")
        raise HTTPException(status_code=503, detail={"error": "Index spot quote is temporarily unavailable."}) from None

@router.post("/supertrend")
def external_index_supertrend(body: IndexSignalRequest | None = None):
    """Return ATM CE/PE last confirmed Supertrend signals; body may be omitted."""
    try:
        request = body or IndexSignalRequest()
        return get_index_ce_pe_supertrend(request.underlying_key, expiry=request.expiry)
    except IndexSignalServiceError as exc:
        raise _service_error(exc) from None
    except Exception:
        logger.exception("Unexpected external index Supertrend route failure")
        raise HTTPException(status_code=503, detail={"error": "Index Supertrend signals are temporarily unavailable."}) from None
