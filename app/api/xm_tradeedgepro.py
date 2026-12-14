"""XM-TradeEdgePro REST status and direct-instrument WebSocket API."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from app.services.xm_tradeedgepro_feed_service import XmTradeEdgeProError

logger = logging.getLogger(__name__)
router = APIRouter(tags=["xm-tradeedgepro"])


def _service(request: Request):
    service = getattr(request.app.state, "xm_tradeedgepro_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="XM-TradeEdgePro service unavailable")
    return service


@router.get("/api/v1/xm-tradeedgepro/status")
def xm_tradeedgepro_status(request: Request) -> dict[str, Any]:
    return _service(request).status()


@router.get("/api/v1/xm-tradeedgepro/{instrument_key:path}/latest")
def xm_tradeedgepro_latest(request: Request, instrument_key: str) -> dict[str, Any]:
    snapshot = _service(request).snapshot(instrument_key)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="No today's XM-TradeEdgePro snapshot")
    return snapshot


@router.websocket("/ws/xm-tradeedgepro/{instrument_key:path}")
async def ws_xm_tradeedgepro(websocket: WebSocket, instrument_key: str) -> None:
    service = websocket.app.state.xm_tradeedgepro_service
    key = instrument_key.strip()
    await websocket.accept()
    try:
        await websocket.send_json({
            "event": "connection_ack",
            "status": "connecting",
            "indicator": "xm_tradeedgepro",
            "instrument": key,
            "message": "XM-TradeEdgePro feed connection accepted; preparing today's snapshot",
            "data_scope": "today_only",
        })
        result = await service.subscribe(key)
        channel = result["channel"]
        await service.broadcaster.register(channel, websocket)
        snapshot = service.snapshot(key)
        if snapshot is not None:
            await websocket.send_json(snapshot)
        await websocket.send_json({
            "event": "feed_ready",
            "status": "connected",
            "indicator": "xm_tradeedgepro",
            "instrument": key,
            "message": "XM-TradeEdgePro feed connected successfully",
            "today_ist_date": result["today_ist_date"],
            "data_scope": "today_only",
        })
        while True:
            # Clients may send ping/keepalive text; feed events are server-pushed.
            await websocket.receive_text()
    except XmTradeEdgeProError as exc:
        try:
            await websocket.send_json({
                "event": "error",
                "status": "failed",
                "indicator": "xm_tradeedgepro",
                "instrument": key,
                "message": str(exc),
            })
            await websocket.close(code=4404, reason=str(exc)[:120])
        except Exception:
            pass
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("XM-TradeEdgePro WebSocket failed instrument=%s", key)
        try:
            await websocket.close(code=1011, reason="XM-TradeEdgePro feed error")
        except Exception:
            pass
    finally:
        if "channel" in locals():
            await service.broadcaster.unregister(channel, websocket)
