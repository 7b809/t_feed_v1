"""Authenticated XM-TradeEdgePro operations API."""
from fastapi import APIRouter, HTTPException, Query
from services.tradeedge.engine import tradeedge_engine

router = APIRouter(prefix="/api/tradeedge", tags=["XM-TradeEdgePro"])


@router.get("/status")
def status():
    return tradeedge_engine.status()


@router.get("/instruments")
def instruments():
    return {
        "status": tradeedge_engine.status(),
        "indicators": tradeedge_engine.status_indicators_all(),
    }


@router.get("/indicators")
def indicators(instrument_key: str | None = None):
    try:
        return tradeedge_engine.status_indicators(instrument_key)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/signals")
def signals(limit: int = Query(100, ge=1, le=500)):
    items = tradeedge_engine.signals(limit)
    return {"items": items, "count": len(items)}


@router.get("/active-trade")
def active_trade(instrument_key: str | None = None):
    return {"active_trade": tradeedge_engine.active_trade(instrument_key)}


@router.post("/rebuild")
def rebuild():
    result = tradeedge_engine.rebuild()
    if result.get("status") != "ok":
        raise HTTPException(status_code=409, detail=result)
    return result


@router.post("/reconcile")
def reconcile():
    return rebuild()
