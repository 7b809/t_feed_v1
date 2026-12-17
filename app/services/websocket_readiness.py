"""Pre-first-candle WebSocket readiness and periodic health lifecycle."""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from app.utils.time_utils import market_session, market_timezone

logger = logging.getLogger(__name__)


class LockedWebSocket:
    """Serialize writes from the broadcaster and lifecycle monitor."""
    def __init__(self, websocket: Any) -> None:
        self.websocket = websocket
        self._lock = asyncio.Lock()

    async def send_json(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            await self.websocket.send_json(payload)


def _first_candle_target(config: Any, interval_minutes: int, day) -> datetime:
    zone = market_timezone(config)
    start, _ = market_session(config)
    return datetime.combine(day, start, tzinfo=zone) + timedelta(
        minutes=max(1, int(interval_minutes)), seconds=10
    )


def first_calculation_at(config: Any, interval_minutes: int = 1) -> datetime:
    """Return today's first completed-candle calculation time, or next weekday."""
    zone = market_timezone(config)
    now = datetime.now(zone)
    day = now.date()
    while day.weekday() >= 5:
        day += timedelta(days=1)
    target = _first_candle_target(config, interval_minutes, day)
    # Preserve today's target if it has passed: an early socket may finish
    # subscribing after the first-candle time and must check today's runtime.
    return target


def is_premarket_connection(config: Any, interval_minutes: int = 1) -> bool:
    """True only when a client connected before today's first candle calculation."""
    zone = market_timezone(config)
    now = datetime.now(zone)
    if now.weekday() >= 5:
        return True
    today_target = _first_candle_target(config, interval_minutes, now.date())
    return now < today_target


def countdown_payload(
    *, indicator: str, instrument: str, interval: str,
    target: datetime, status: str = "pending",
    last_calculation_at: str | None = None,
) -> dict[str, Any]:
    now = datetime.now(target.tzinfo)
    return {
        "event": "calculation_status",
        "status": status,
        "indicator": indicator,
        "instrument_key": instrument,
        "instrument": instrument,
        "interval": interval,
        "next_calculation_at": target.isoformat(),
        "seconds_remaining": max(0, math.ceil((target - now).total_seconds())),
        "last_calculation_at": last_calculation_at,
        "message": (
            f"Waiting for the first completed {interval} candle; "
            f"expected calculation at {target.strftime('%H:%M:%S %Z')}."
            if status in {"pending", "delayed"}
            else "The first completed-candle calculation is ready."
        ),
    }


async def run_premarket_monitor(
    *,
    send: Callable[[dict[str, Any]], Awaitable[None]],
    get_status: Callable[[], dict[str, Any]],
    on_ready: Callable[[dict[str, Any]], Awaitable[None]],
    config: Any,
    indicator: str,
    instrument: str,
    interval: str,
    interval_minutes: int = 1,
    health_interval_seconds: int = 30,
) -> None:
    """Emit countdown until real readiness, then continue 30s health updates."""
    target = first_calculation_at(config, interval_minutes)
    last_error: str | None = None
    ready_notified = False
    loop = asyncio.get_running_loop()
    next_health = loop.time() + max(5, health_interval_seconds)
    try:
        initial = get_status()
        if initial.get("ready"):
            await send(countdown_payload(
                indicator=indicator, instrument=instrument, interval=interval,
                target=target, status="completed",
                last_calculation_at=initial.get("last_calculation_at"),
            ))
            await on_ready(initial)
            ready_notified = True
        else:
            await send(countdown_payload(
                indicator=indicator, instrument=instrument, interval=interval,
                target=target, status="pending",
                last_calculation_at=initial.get("last_calculation_at"),
            ))
        while True:
            try:
                state = get_status()
                last_error = state.get("last_error")
                if state.get("ready") and not ready_notified:
                    await send(countdown_payload(
                        indicator=indicator, instrument=instrument, interval=interval,
                        target=target, status="completed",
                        last_calculation_at=state.get("last_calculation_at"),
                    ))
                    await on_ready(state)
                    ready_notified = True
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                logger.exception(
                    "WebSocket readiness check failed indicator=%s instrument=%s",
                    indicator, instrument,
                )
                state = {}
            now = datetime.now(target.tzinfo)
            if loop.time() >= next_health:
                next_at = state.get("next_calculation_at")
                if not next_at and state.get("last_calculation_at"):
                    try:
                        last_at = datetime.fromisoformat(state["last_calculation_at"])
                        next_at = (last_at + timedelta(seconds=health_interval_seconds)).isoformat()
                    except (TypeError, ValueError):
                        next_at = target.isoformat() if not ready_notified else None
                if not ready_notified:
                    next_at = target.isoformat()
                await send({
                    "event": "health",
                    "status": (
                        "degraded" if last_error or (ready_notified and state.get("service_running") is False)
                        else ("healthy" if ready_notified else "waiting")
                    ),
                    "indicator": indicator,
                    "instrument_key": instrument,
                    "instrument": instrument,
                    "interval": interval,
                    "connected": True,
                    "calculation_status": (
                        "completed" if ready_notified
                        else ("delayed" if now >= target else "pending")
                    ),
                    "last_calculation_at": state.get("last_calculation_at"),
                    "next_calculation_at": next_at,
                    "seconds_remaining": (
                        max(0, math.ceil((target - now).total_seconds()))
                        if not ready_notified else None
                    ),
                    "last_error": last_error,
                    "timestamp": now.isoformat(),
                })
                next_health = loop.time() + max(5, health_interval_seconds)
            await asyncio.sleep(1)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception(
            "WebSocket health monitor stopped indicator=%s instrument=%s",
            indicator, instrument,
        )
