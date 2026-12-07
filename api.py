"""Authenticated JSON-only WebSocket API for option-chain batches."""
import asyncio
import hmac
import json
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect

from background_engine import run_background_engine
from config import settings
from core.logger import get_logger
from core.mongo_client import close_mongo_client
from streaming import hub

logger = get_logger(__name__)
IST = ZoneInfo("Asia/Kolkata")


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = None
    if settings.option_chain_background_enabled:
        task = asyncio.create_task(run_background_engine(), name="option-chain-background-engine")
    else:
        logger.warning("Background engine disabled by configuration")
    logger.info("Option-chain WebSocket API starting on port %s", settings.api_port)
    try:
        yield
    finally:
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await asyncio.to_thread(close_mongo_client)
        logger.info("Option-chain WebSocket API stopped")


app = FastAPI(title="Option Chain Streaming API", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "option-chain-stream",
        "background_enabled": settings.option_chain_background_enabled,
        "configured_indices": sorted((settings.index_instrument_keys or {}).keys()),
        "timestamp": datetime.now(IST).isoformat(timespec="seconds"),
    }


async def _send_error(websocket: WebSocket, code: str, message: str):
    await websocket.send_json({
        "type": "error", "status": "failed", "code": code, "message": message,
        "timestamp": datetime.now(IST).isoformat(timespec="seconds"),
    })


async def _send_with_timeout(websocket: WebSocket, payload: dict):
    await asyncio.wait_for(
        websocket.send_json(payload),
        timeout=settings.ws_client_timeout_seconds,
    )


def _heartbeat(index: str) -> dict:
    return {
        "type": "heartbeat", "status": "alive", "index": index,
        "timestamp": datetime.now(IST).isoformat(timespec="seconds"),
    }


async def _sender(websocket: WebSocket, queue: asyncio.Queue, index: str):
    loop = asyncio.get_running_loop()
    next_heartbeat = loop.time() + settings.ws_heartbeat_interval_seconds
    while True:
        remaining = max(0.0, next_heartbeat - loop.time())
        try:
            payload = await asyncio.wait_for(queue.get(), timeout=remaining)
        except asyncio.TimeoutError:
            payload = _heartbeat(index)
            next_heartbeat = loop.time() + settings.ws_heartbeat_interval_seconds
        await _send_with_timeout(websocket, payload)
        if loop.time() >= next_heartbeat:
            await _send_with_timeout(websocket, _heartbeat(index))
            next_heartbeat = loop.time() + settings.ws_heartbeat_interval_seconds


async def _receiver(websocket: WebSocket, index: str):
    while True:
        raw = await websocket.receive_text()
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("[%s] Ignoring non-JSON client frame", index)
            continue
        if isinstance(message, dict) and message.get("type") == "ping":
            continue


@app.websocket("/ws/option-chain/{index}")
async def option_chain_websocket(
    websocket: WebSocket,
    index: str,
    api_key: str = Query(default=""),
):
    index = index.strip().upper()
    configured = settings.index_instrument_keys or {}
    await websocket.accept()

    if not settings.ws_api_token:
        await _send_error(websocket, "AUTH_NOT_CONFIGURED", "WebSocket authentication is not configured")
        await websocket.close(code=1011)
        return
    if not api_key or not hmac.compare_digest(api_key, settings.ws_api_token):
        logger.warning("Rejected WebSocket authentication for index=%s", index)
        await _send_error(websocket, "UNAUTHORIZED", "Invalid WebSocket API token")
        await websocket.close(code=4401)
        return
    if index not in configured:
        await _send_error(websocket, "UNSUPPORTED_INDEX", f"Index '{index}' is not configured")
        await websocket.close(code=4404)
        return

    queue = await hub.subscribe(index)
    await websocket.send_json({
        "type": "connection", "status": "connected", "index": index,
        "message": "WebSocket connection established",
        "timestamp": datetime.now(IST).isoformat(timespec="seconds"),
    })
    logger.info("WebSocket connected: index=%s", index)

    sender_task = asyncio.create_task(_sender(websocket, queue, index))
    receiver_task = asyncio.create_task(_receiver(websocket, index))
    try:
        done, pending = await asyncio.wait(
            {sender_task, receiver_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            error = task.exception()
            if error:
                raise error
    except WebSocketDisconnect:
        logger.info("WebSocket disconnected: index=%s", index)
    except Exception:
        logger.exception("WebSocket session ended unexpectedly: index=%s", index)
    finally:
        for task in (sender_task, receiver_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(sender_task, receiver_task, return_exceptions=True)
        await hub.unsubscribe(index, queue)
        try:
            await websocket.close()
        except Exception:
            pass
        logger.info("WebSocket cleanup completed: index=%s", index)
