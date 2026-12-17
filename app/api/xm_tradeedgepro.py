"""XM-TradeEdgePro REST and single/multi-instrument WebSocket APIs."""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from app.services.xm_tradeedgepro_feed_service import XmTradeEdgeProError
from app.services.websocket_readiness import LockedWebSocket, countdown_payload, first_calculation_at, is_premarket_connection, run_premarket_monitor

logger = logging.getLogger(__name__)
router = APIRouter(tags=["xm-tradeedgepro"])
IST = ZoneInfo("Asia/Kolkata")


class XmTradeEdgeProInstrument(BaseModel):
    instrument_key: str
    trading_symbol: str


class XmTradeEdgeProBatchLatestRequest(BaseModel):
    instruments: list[XmTradeEdgeProInstrument] | None = None
    # Backward compatibility for clients still sending the old key-only payload.
    instrument_keys: list[str] | None = None
    adv: bool = False
    index: str | None = None
    expiry: str | None = None




class _QueuedSocket:
    """WebSocket-compatible broadcaster target; one task owns actual socket writes."""

    def __init__(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self.queue = queue

    async def send_json(self, payload: dict[str, Any]) -> None:
        await self.queue.put(payload)


def normalize_instruments(raw: Any, maximum: int) -> list[dict[str, str]]:
    """Validate and de-duplicate client-supplied direct instrument keys."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("instruments must be a non-empty array")
    normalized: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"instruments[{index}] must be an object")
        key = str(item.get("instrument_key") or "").strip()
        if not key or "|" not in key or len(key) > 200:
            raise ValueError(f"instruments[{index}].instrument_key is invalid")
        if key in seen:
            continue
        seen.add(key)
        symbol = str(item.get("trading_symbol") or "").strip()[:120]
        normalized.append({"instrument_key": key, "trading_symbol": symbol})
    if not normalized:
        raise ValueError("No valid instruments were supplied")
    if len(normalized) > maximum:
        raise ValueError(f"Maximum {maximum} unique instruments are allowed per connection")
    return normalized


def _service(request: Request):
    service = getattr(request.app.state, "xm_tradeedgepro_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="XM-TradeEdgePro service unavailable")
    return service


@router.get("/api/v1/xm-tradeedgepro/status")
def xm_tradeedgepro_status(request: Request) -> dict[str, Any]:
    return _service(request).status()


@router.post("/api/v1/xm-tradeedgepro/latest/batch")
async def xm_tradeedgepro_latest_batch(request: Request, payload: XmTradeEdgeProBatchLatestRequest) -> dict[str, Any]:
    """Read the latest signal across available candle history for instrument descriptors."""
    started = time.perf_counter()
    request_id = f"xm-batch-{uuid.uuid4().hex[:12]}"
    service = _service(request)

    if payload.adv:
        if payload.instruments is not None and payload.instrument_keys is not None:
            raise HTTPException(status_code=422, detail="Send either instruments or instrument_keys, not both")
        if not payload.index or not payload.index.strip():
            raise HTTPException(status_code=422, detail="index is required when adv=true")
        advanced_service = getattr(request.app.state, "xm_tradeedgepro_advanced_service", None)
        if advanced_service is None:
            raise HTTPException(status_code=503, detail="Advanced option-chain service unavailable")
        try:
            option_metadata, generated_items, resolved_expiry = await advanced_service.generate(
                payload.index, payload.expiry
            )
            option_by_key = {
                item["instrument_key"]: item["option_chain"] for item in generated_items
            }
            # The option CLI already returns authoritative contract metadata.
            # Pass it through to the calculator so generated contracts do not
            # trigger a redundant Market Engine V5 instrument-search lookup.
            canonical_index = str(option_metadata.get("index") or payload.index).strip().upper()
            underlying_by_index = {
                "NIFTY": "NIFTY",
                "BANKNIFTY": "NIFTY BANK",
                "MIDCPNIFTY": "NIFTY MID SELECT",
                "SENSEX": "SENSEX",
            }
            normalized = []
            for generated_item in generated_items:
                key = generated_item["instrument_key"]
                symbol = generated_item["trading_symbol"]
                option_chain = generated_item.get("option_chain") or {}
                instrument_type = str(
                    option_chain.get("instrument_type")
                    or option_chain.get("strike_type")
                    or ("INDEX" if key.startswith(("NSE_INDEX|", "BSE_INDEX|")) else "")
                ).upper()
                instrument_metadata = {
                    "instrument_key": key,
                    "canonical": canonical_index,
                    "underlying": underlying_by_index.get(canonical_index, canonical_index),
                    "trading_symbol": symbol,
                    "strike_type": instrument_type,
                    "strike_price": option_chain.get("strike_price"),
                    "expiry": (
                        None if instrument_type == "INDEX"
                        else option_chain.get("expiry") or resolved_expiry
                    ),
                }
                normalized.append({
                    "instrument_key": key,
                    "trading_symbol": symbol,
                    "metadata": instrument_metadata,
                })
            generated_count = len(normalized)
            seen_advanced = {item["instrument_key"] for item in normalized}
            extra_count = 0
            if payload.instruments is not None:
                for position, item in enumerate(payload.instruments):
                    key = item.instrument_key.strip()
                    symbol = item.trading_symbol.strip()
                    if not key or "|" not in key or len(key) > 200:
                        raise HTTPException(status_code=422, detail=f"instruments[{position}].instrument_key is invalid")
                    if not symbol or len(symbol) > 120:
                        raise HTTPException(status_code=422, detail=f"instruments[{position}].trading_symbol must be 1-120 characters")
                    extra_count += 1
                    if key not in seen_advanced:
                        seen_advanced.add(key)
                        normalized.append({"instrument_key": key, "trading_symbol": symbol})
            elif payload.instrument_keys is not None:
                for position, raw_key in enumerate(payload.instrument_keys):
                    key = raw_key.strip() if isinstance(raw_key, str) else ""
                    if not key or "|" not in key or len(key) > 200:
                        raise HTTPException(status_code=422, detail=f"instrument_keys[{position}] must be a valid direct instrument key")
                    extra_count += 1
                    if key not in seen_advanced:
                        seen_advanced.add(key)
                        normalized.append({"instrument_key": key, "trading_symbol": ""})
            maximum = service.config.xm_tradeedgepro_max_batch_size
            if len(normalized) > maximum:
                raise HTTPException(status_code=422, detail=f"Maximum {maximum} unique instruments are allowed per request")
            logger.info(
                "XM-TRADEEDGE-ADV request_started request_id=%s index=%s expiry=%s generated=%d extras=%d unique=%d",
                request_id, option_metadata.get("index"), resolved_expiry,
                generated_count, extra_count, len(normalized),
            )
            results = await service.latest_batch(normalized)
            combined_results = []
            for result in results:
                key = result.get("instrument_key")
                combined_results.append({
                    **result,
                    "option_chain": option_by_key.get(key),
                    "tradeedgepro": {
                        field: value for field, value in result.items()
                        if field not in {"instrument_key", "trading_symbol"}
                    },
                })
            success_count = sum(item.get("status") == "success" for item in results)
            failed_count = len(results) - success_count
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            response = {
                "success": True,
                "indicator": "xm_tradeedgepro",
                "advanced": True,
                "request_id": request_id,
                "metadata": option_metadata,
                "summary": {
                    "index": option_metadata.get("index", payload.index.upper()),
                    "expiry": resolved_expiry,
                    "generated_option_count": generated_count,
                    "additional_instrument_count": extra_count,
                    "requested_count": generated_count + extra_count,
                    "unique_count": len(normalized),
                    "duplicate_count": generated_count + extra_count - len(normalized),
                    "success_count": success_count,
                    "failed_count": failed_count,
                },
                "requested_count": generated_count + extra_count,
                "unique_count": len(normalized),
                "duplicate_count": generated_count + extra_count - len(normalized),
                "success_count": success_count,
                "failed_count": failed_count,
                "generated_at": datetime.now(IST).isoformat(),
                "data_scope": "available_history",
                "results": combined_results,
            }
            logger.info(
                "XM-TRADEEDGE-ADV request_completed request_id=%s index=%s expiry=%s success=%d failed=%d duration_ms=%.2f",
                request_id, option_metadata.get("index"), resolved_expiry,
                success_count, failed_count, elapsed_ms,
            )
            return response
        except HTTPException:
            raise
        except ValueError as exc:
            logger.warning("XM-TRADEEDGE-ADV invalid_request request_id=%s error=%s", request_id, str(exc)[:300])
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("XM-TRADEEDGE-ADV request_failed request_id=%s", request_id)
            from app.services.xm_tradeedgepro_advanced_service import OptionInstrumentCommandError
            if isinstance(exc, OptionInstrumentCommandError):
                raise HTTPException(status_code=503, detail={"message": str(exc), "request_id": request_id}) from exc
            raise HTTPException(status_code=500, detail={"message": "Unable to retrieve advanced XM-TradeEdgePro data", "request_id": request_id}) from exc

    if payload.instruments is not None and payload.instrument_keys is not None:
        raise HTTPException(status_code=422, detail="Send either instruments or instrument_keys, not both")

    normalized: list[dict[str, str]] = []
    seen: set[str] = set()
    if payload.instruments is not None:
        raw_items = payload.instruments
        if not raw_items:
            raise HTTPException(status_code=422, detail="instruments must be a non-empty array")
        for index, item in enumerate(raw_items):
            key = item.instrument_key.strip()
            symbol = item.trading_symbol.strip()
            if not key or "|" not in key or len(key) > 200:
                raise HTTPException(status_code=422, detail=f"instruments[{index}].instrument_key is invalid")
            if not symbol or len(symbol) > 120:
                raise HTTPException(status_code=422, detail=f"instruments[{index}].trading_symbol must be 1-120 characters")
            if key not in seen:
                seen.add(key)
                normalized.append({"instrument_key": key, "trading_symbol": symbol})
        requested_count = len(raw_items)
    else:
        raw_keys = payload.instrument_keys or []
        if not raw_keys:
            raise HTTPException(status_code=422, detail="instruments must be a non-empty array")
        for index, raw_key in enumerate(raw_keys):
            key = raw_key.strip() if isinstance(raw_key, str) else ""
            if not key or "|" not in key or len(key) > 200:
                raise HTTPException(status_code=422, detail=f"instrument_keys[{index}] must be a valid direct instrument key")
            if key not in seen:
                seen.add(key)
                normalized.append({"instrument_key": key, "trading_symbol": ""})
        requested_count = len(raw_keys)

    maximum = service.config.xm_tradeedgepro_max_batch_size
    if len(normalized) > maximum:
        raise HTTPException(status_code=422, detail=f"Maximum {maximum} unique instruments are allowed per request")

    logger.info("XM-TRADEEDGE-BATCH request_started request_id=%s requested=%d unique=%d", request_id, requested_count, len(normalized))
    try:
        results = await service.latest_batch(normalized)
        success_count = sum(item.get("status") == "success" for item in results)
        failed_count = len(results) - success_count
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        response = {
            "success": True,  # Request completed; per-instrument failures are reported below.
            "indicator": "xm_tradeedgepro",
            "request_id": request_id,
            "requested_count": requested_count,
            "unique_count": len(normalized),
            "duplicate_count": requested_count - len(normalized),
            "success_count": success_count,
            "failed_count": failed_count,
            "generated_at": datetime.now(IST).isoformat(),
            "data_scope": "available_history",
            "results": results,
        }
        logger.info("XM-TRADEEDGE-BATCH request_completed request_id=%s success=%d failed=%d duration_ms=%.2f", request_id, success_count, failed_count, elapsed_ms)
        return response
    except HTTPException:
        raise
    except Exception:
        logger.exception("XM-TRADEEDGE-BATCH request_failed request_id=%s", request_id)
        raise HTTPException(status_code=500, detail={"message": "Unable to retrieve XM-TradeEdgePro batch data", "request_id": request_id})

@router.get("/api/v1/xm-tradeedgepro/{instrument_key:path}/latest")
def xm_tradeedgepro_latest(request: Request, instrument_key: str) -> dict[str, Any]:
    snapshot = _service(request).snapshot(instrument_key)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="No today's XM-TradeEdgePro snapshot")
    return snapshot


async def _multi_writer(websocket: WebSocket, queue: asyncio.Queue[dict[str, Any]]) -> None:
    """The only coroutine allowed to write to a multi-feed client socket."""
    try:
        while True:
            payload = await queue.get()
            await websocket.send_json(payload)
    except asyncio.CancelledError:
        raise
    except WebSocketDisconnect:
        logger.info("XM-TradeEdgePro multi writer disconnected")
    except Exception:
        logger.exception("XM-TradeEdgePro multi writer failed")


async def _subscribe_multi_instrument(
    websocket: WebSocket,
    service: Any,
    queued_socket: _QueuedSocket,
    item: dict[str, str],
    subscribed: set[str],
    *,
    premarket_connection: bool = False,
    monitor_tasks: dict[str, asyncio.Task] | None = None,
) -> dict[str, Any]:
    key = item["instrument_key"]
    if key in subscribed:
        return {"instrument_key": key, "status": "already_subscribed"}
    acquired = False
    try:
        result = await service.subscribe(key)
        acquired = True
        channel = result["channel"]
        # Register before reading the snapshot so subsequent live events are queued.
        await service.broadcaster.register(channel, queued_socket)
        subscribed.add(key)
        async def send_snapshot_and_ready(state: dict[str, Any] | None = None) -> None:
            snapshot = service.snapshot(key)
            if snapshot is not None:
                await queued_socket.send_json({
                    "event": "instrument_snapshot", "instrument_key": key,
                    "trading_symbol": (snapshot.get("signals") or [{}])[0].get("trading_symbol")
                        or item.get("trading_symbol") or None, "data": snapshot,
                })
            else:
                await queued_socket.send_json({
                    "event": "instrument_snapshot", "instrument_key": key,
                    "trading_symbol": item.get("trading_symbol") or None,
                    "data": {"event": "snapshot", "indicator": "xm_tradeedgepro",
                        "instrument": key, "data_scope": "today_only", "signals": [], "signal_count": 0},
                })
            await queued_socket.send_json({
                "event": "instrument_ready", "instrument_key": key,
                "status": "connected", "today_ist_date": result.get("today_ist_date"),
            })

        if premarket_connection:
            target = first_calculation_at(service.config, 1)
            readiness = service.websocket_readiness(key)
            await queued_socket.send_json(countdown_payload(
                indicator="xm_tradeedgepro", instrument=key, interval="1m",
                target=target, status="pending",
                last_calculation_at=readiness.get("last_calculation_at"),
            ))
            if monitor_tasks is not None:
                monitor_tasks[key] = asyncio.create_task(run_premarket_monitor(
                    send=queued_socket.send_json,
                    get_status=lambda: service.websocket_readiness(key),
                    on_ready=send_snapshot_and_ready, config=service.config,
                    indicator="xm_tradeedgepro", instrument=key, interval="1m",
                ), name=f"xm-tradeedgepro-ws-health-{key}")
        else:
            await send_snapshot_and_ready()
        logger.info(
            "XM-TradeEdgePro multi instrument subscribed client=%s instrument=%s",
            id(websocket), key,
        )
        return {"instrument_key": key, "status": "subscribed"}
    except XmTradeEdgeProError as exc:
        logger.warning(
            "XM-TradeEdgePro multi instrument initialization rejected client=%s instrument=%s error=%s",
            id(websocket), key, str(exc)[:250],
        )
        await queued_socket.send_json({
            "event": "instrument_error",
            "instrument_key": key,
            "status": "failed",
            "message": str(exc),
        })
        return {"instrument_key": key, "status": "failed", "message": str(exc)}
    except Exception as exc:
        logger.exception(
            "XM-TradeEdgePro multi instrument initialization failed client=%s instrument=%s",
            id(websocket), key,
        )
        if key in subscribed:
            try:
                await service.broadcaster.unregister(service._channel(key), queued_socket)
            except Exception:
                logger.exception("XM-TradeEdgePro failed to unregister partially initialized instrument=%s", key)
            subscribed.discard(key)
        if acquired:
            try:
                await service.unsubscribe(key)
            except Exception:
                logger.exception("XM-TradeEdgePro failed to release partially initialized instrument=%s", key)
        await queued_socket.send_json({
            "event": "instrument_error",
            "instrument_key": key,
            "status": "failed",
            "message": "Instrument initialization failed",
        })
        return {"instrument_key": key, "status": "failed", "message": str(exc)[:200]}


@router.websocket("/ws/xm-tradeedgepro/multi")
async def _multi_service_health_monitor(send, service: Any, interval_seconds: int = 30) -> None:
    """Report processor-level health independently of per-instrument readiness."""
    try:
        while True:
            await asyncio.sleep(max(5, interval_seconds))
            status = service.status()
            task = getattr(service, "_live_task", None)
            running = task is not None and not task.done()
            last_at = status.get("last_cycle_at")
            next_at = None
            if last_at:
                try:
                    next_at = (datetime.fromisoformat(last_at) + timedelta(
                        seconds=max(5, service.config.xm_tradeedgepro_poll_seconds)
                    )).isoformat()
                except (TypeError, ValueError):
                    next_at = None
            await send({
                "event": "health", "scope": "service", "indicator": "xm_tradeedgepro",
                "status": "healthy" if running else "degraded",
                "service_running": running, "connected": True,
                "calculation_status": "running" if running else "unavailable",
                "last_calculation_at": last_at, "next_calculation_at": next_at,
                "active_instruments": status.get("subscription_count", 0),
                "cycle_number": status.get("cycle_number", 0),
                "timestamp": datetime.now(IST).isoformat(),
            })
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("XM-TradeEdgePro multi service health monitor failed")


async def ws_xm_tradeedgepro_multi(websocket: WebSocket) -> None:
    """One client socket multiplexing independently managed instrument feeds."""
    service = websocket.app.state.xm_tradeedgepro_service
    maximum = service.config.xm_tradeedgepro_max_instruments_per_connection
    await websocket.accept()

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
    queued_socket = _QueuedSocket(queue)
    subscribed: set[str] = set()
    monitor_tasks: dict[str, asyncio.Task] = {}
    premarket_connection = is_premarket_connection(service.config, 1)
    writer = asyncio.create_task(
        _multi_writer(websocket, queue),
        name=f"xm-tradeedgepro-multi-writer-{id(websocket)}",
    )
    health_task = None
    if premarket_connection:
        health_task = asyncio.create_task(
            _multi_service_health_monitor(queued_socket.send_json, service, 30),
            name=f"xm-tradeedgepro-multi-service-health-{id(websocket)}",
        )

    async def emit(payload: dict[str, Any]) -> None:
        await queue.put(payload)

    try:
        await emit({
            "event": "connection_ack",
            "status": "connected",
            "indicator": "xm_tradeedgepro",
            "mode": "multi_instrument",
            "max_instruments": maximum,
            "message": "Send {action: subscribe, instruments: [...]} to initialize feeds",
        })

        while True:
            raw_message = await websocket.receive_text()
            try:
                message = json.loads(raw_message)
            except json.JSONDecodeError:
                await emit({
                    "event": "protocol_error",
                    "message": "WebSocket messages must contain valid JSON",
                })
                continue

            if not isinstance(message, dict):
                await emit({"event": "protocol_error", "message": "Message must be a JSON object"})
                continue

            action = str(message.get("action") or "").strip().lower()
            if action == "ping":
                await emit({"event": "pong"})
                continue

            if action == "subscribe":
                try:
                    items = normalize_instruments(message.get("instruments"), maximum)
                    new_items = [item for item in items if item["instrument_key"] not in subscribed]
                    if len(subscribed) + len(new_items) > maximum:
                        raise ValueError(
                            f"Subscription would exceed the {maximum}-instrument connection limit"
                        )
                except ValueError as exc:
                    await emit({"event": "subscription_error", "message": str(exc)})
                    continue

                # Initialize concurrently; each failure is isolated to its instrument.
                results = await asyncio.gather(
                    *(
                        _subscribe_multi_instrument(
                            websocket, service, queued_socket, item, subscribed,
                            premarket_connection=premarket_connection,
                            monitor_tasks=monitor_tasks,
                        )
                        for item in new_items
                    ),
                    return_exceptions=True,
                )
                statuses: list[dict[str, Any]] = []
                for item, result in zip(new_items, results):
                    if isinstance(result, BaseException):
                        logger.exception(
                            "XM-TradeEdgePro multi subscribe task failed instrument=%s",
                            item["instrument_key"],
                            exc_info=(type(result), result, result.__traceback__),
                        )
                        statuses.append({
                            "instrument_key": item["instrument_key"],
                            "status": "failed",
                            "message": str(result)[:200],
                        })
                    else:
                        statuses.append(result)
                await emit({
                    "event": "subscription_ack",
                    "requested_count": len(items),
                    "active_count": len(subscribed),
                    "results": statuses,
                })
                continue

            if action == "unsubscribe":
                keys = message.get("instrument_keys")
                if not isinstance(keys, list):
                    await emit({
                        "event": "subscription_error",
                        "message": "instrument_keys must be an array",
                    })
                    continue
                removed: list[str] = []
                for raw_key in keys:
                    key = str(raw_key or "").strip()
                    if key not in subscribed:
                        continue
                    channel = service._channel(key)
                    await service.broadcaster.unregister(channel, queued_socket)
                    subscribed.discard(key)
                    task = monitor_tasks.pop(key, None)
                    if task is not None:
                        task.cancel()
                    await service.unsubscribe(key)
                    removed.append(key)
                await emit({
                    "event": "unsubscription_ack",
                    "removed": removed,
                    "active_count": len(subscribed),
                })
                continue

            await emit({
                "event": "protocol_error",
                "message": "Supported actions: subscribe, unsubscribe, ping",
            })

    except WebSocketDisconnect:
        logger.info(
            "XM-TradeEdgePro multi client disconnected client=%s instruments=%d",
            id(websocket), len(subscribed),
        )
    except Exception:
        logger.exception(
            "XM-TradeEdgePro multi WebSocket failed client=%s",
            id(websocket),
        )
        try:
            await websocket.close(code=1011, reason="XM-TradeEdgePro multi-feed error")
        except Exception:
            logger.debug("XM-TradeEdgePro multi socket already closed", exc_info=True)
    finally:
        for task in list(monitor_tasks.values()):
            task.cancel()
        for task in list(monitor_tasks.values()):
            try:
                await task
            except asyncio.CancelledError:
                pass
        monitor_tasks.clear()
        for key in list(subscribed):
            try:
                await service.broadcaster.unregister(service._channel(key), queued_socket)
                await service.unsubscribe(key)
            except Exception:
                logger.exception(
                    "XM-TradeEdgePro multi cleanup failed client=%s instrument=%s",
                    id(websocket), key,
                )
        if health_task is not None:
            health_task.cancel()
            try:
                await health_task
            except asyncio.CancelledError:
                pass
        writer.cancel()
        try:
            await writer
        except asyncio.CancelledError:
            pass
        logger.info("XM-TradeEdgePro multi connection cleanup complete client=%s", id(websocket))


@router.websocket("/ws/xm-tradeedgepro/{instrument_key:path}")
async def ws_xm_tradeedgepro(websocket: WebSocket, instrument_key: str) -> None:
    service = websocket.app.state.xm_tradeedgepro_service
    key = instrument_key.strip()
    channel = service._channel(key)
    premarket_connection = is_premarket_connection(service.config, 1)
    await websocket.accept()
    socket = LockedWebSocket(websocket)
    acquired = False
    monitor = None
    try:
        await socket.send_json({
            "event": "connection_ack",
            "status": "connecting",
            "indicator": "xm_tradeedgepro",
            "instrument": key,
            "message": "XM-TradeEdgePro feed connection accepted; preparing today's snapshot",
            "data_scope": "today_only",
        })
        result = await service.subscribe(key)
        acquired = True
        await service.broadcaster.register(channel, socket)
        if premarket_connection:
            async def on_ready(state: dict[str, Any]) -> None:
                snapshot = service.snapshot(key)
                if snapshot is not None:
                    await socket.send_json(snapshot)
                await socket.send_json({
                    "event": "feed_ready", "status": "connected",
                    "indicator": "xm_tradeedgepro", "instrument": key,
                    "message": "XM-TradeEdgePro first-candle calculation completed",
                    "today_ist_date": result["today_ist_date"], "data_scope": "today_only",
                })
            monitor = asyncio.create_task(run_premarket_monitor(
                send=socket.send_json,
                get_status=lambda: service.websocket_readiness(key),
                on_ready=on_ready, config=service.config,
                indicator="xm_tradeedgepro", instrument=key, interval="1m",
            ), name=f"xm-tradeedgepro-ws-health-{key}")
        else:
            snapshot = service.snapshot(key)
            if snapshot is not None:
                await socket.send_json(snapshot)
            await socket.send_json({
                "event": "feed_ready", "status": "connected",
                "indicator": "xm_tradeedgepro", "instrument": key,
                "message": "XM-TradeEdgePro feed connected successfully",
                "today_ist_date": result["today_ist_date"], "data_scope": "today_only",
            })
        while True:
            await websocket.receive_text()
    except XmTradeEdgeProError as exc:
        logger.warning("XM-TradeEdgePro WebSocket rejected instrument=%s error=%s", key, str(exc))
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
            logger.debug("Unable to send single-feed error response", exc_info=True)
    except WebSocketDisconnect:
        logger.info("XM-TradeEdgePro single client disconnected instrument=%s", key)
    except Exception:
        logger.exception("XM-TradeEdgePro WebSocket failed instrument=%s", key)
        try:
            await websocket.close(code=1011, reason="XM-TradeEdgePro feed error")
        except Exception:
            logger.debug("Single-feed socket already closed", exc_info=True)
    finally:
        if monitor is not None:
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass
        try:
            await service.broadcaster.unregister(channel, socket)
            if acquired:
                await service.unsubscribe(key)
        except Exception:
            logger.exception("XM-TradeEdgePro single-feed cleanup failed instrument=%s", key)
