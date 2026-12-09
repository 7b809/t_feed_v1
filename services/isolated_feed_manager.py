"""Multi-interval Supertrend WebSocket capture for isolated option legs.

Uses the same upstream contracts as orderflow_v1:
  /ws/supertrend/{URL-encoded instrument key}

Each raw JSON event is appended to a daily JSONL file. The feed clients run
on a dedicated asyncio loop so the synchronous isolation scanner is never
blocked by WebSocket lifetime or reconnect handling.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import websockets

from core.config import (
    ISOLATED_WS_INITIAL_BACKOFF_SECONDS,
    ISOLATED_WS_MAX_BACKOFF_SECONDS,
    SUPERTREND_INTERVALS,
)
from core.logger import get_logger

logger = get_logger(__file__)
IST = ZoneInfo("Asia/Kolkata")


def _now():
    return datetime.now(IST)


def _inside_session(now=None):
    now = now or _now()
    return now.weekday() < 5 and dt_time(9, 15) <= now.time().replace(tzinfo=None) < dt_time(15, 30)


def _session_closed(now=None, trade_date: str | None = None) -> bool:
    """Return True after the cash session or when this worker's trade date expires."""
    now = now or _now()
    if trade_date and now.date().isoformat() != str(trade_date):
        return True
    return now.weekday() >= 5 or now.time().replace(tzinfo=None) >= dt_time(15, 30)


def _until_session(now=None):
    now = now or _now()
    if now.weekday() >= 5:
        days_ahead = 7 - now.weekday()
        boundary = (now + timedelta(days=days_ahead)).replace(hour=9, minute=15, second=0, microsecond=0)
    elif now.time().replace(tzinfo=None) < dt_time(9, 15):
        boundary = now.replace(hour=9, minute=15, second=0, microsecond=0)
    else:
        boundary = (now + timedelta(days=1)).replace(hour=9, minute=15, second=0, microsecond=0)
        while boundary.weekday() >= 5:
            boundary += timedelta(days=1)
    return max(1.0, (boundary - now).total_seconds())


def _safe(value):
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in str(value))[:100]


class IsolatedFeedManager:
    def __init__(self):
        self.enabled_st = os.getenv("ISOLATED_SUPERTREND_ENABLED", "true").lower() == "true"
        self.base_url = os.getenv("EMA_WS_BASE_URL", "wss://ema.novag7.in").strip().rstrip("/")
        self.require_today_scope = os.getenv("REQUIRE_TODAY_ONLY_SCOPE", "true").lower() == "true"
        self.supertrend_intervals = list(SUPERTREND_INTERVALS)
        self.root = Path(os.getenv("ISOLATED_DATA_DIR", "data/isolated"))
        self._loop = None
        self._thread = None
        self._tasks = {}
        self._lock = threading.Lock()
        self._status = {}
        self._active_isolation_id = None
        self._active_isolation_record = None
        self._market_feed = None
        self._market_listener = None
        self._market_listener_isolation_id = None
        self._pending_monitor_keys = set()
        self._first_tick_seen = set()

    def _ensure_loop(self):
        with self._lock:
            if self._loop and self._loop.is_running():
                return
            ready = threading.Event()
            def runner():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                ready.set()
                loop.run_forever()
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()
            self._thread = threading.Thread(target=runner, name="isolated-feed-loop", daemon=True)
            self._thread.start()
        ready.wait(timeout=5)

    def start_isolation(self, record: dict):
        legs = [
            ("isolated", record.get("instrument_key"), record.get("trading_symbol")),
            ("opposite", (record.get("opposite_leg") or {}).get("instrument_key"),
             (record.get("opposite_leg") or {}).get("trading_symbol")),
        ]
        valid = [(role, key, symbol) for role, key, symbol in legs if key]
        if not valid:
            logger.warning("No instrument keys available for Supertrend subscription")
            return
        self._ensure_loop()
        trade_date = str(record.get("trade_date_ist") or _now().date())
        isolation_id = str(
            record.get("isolation_id")
            or f"{trade_date}__{record.get('instrument_key') or 'unknown'}"
        )

        # A corrected contract pair has a different logical isolation ID.
        # Cancel old workers before scheduling the replacement pair.
        if self._active_isolation_id and self._active_isolation_id != isolation_id:
            for old_key, future in list(self._tasks.items()):
                if old_key[0] != isolation_id:
                    future.cancel()
                    old_status_key = "|".join(str(part) for part in old_key)
                    self._status[old_status_key] = {
                        **self._status.get(old_status_key, {}),
                        "state": "superseded",
                        "superseded_by": isolation_id,
                    }
                    self._tasks.pop(old_key, None)
            logger.warning(
                "Superseded isolated Supertrend workers old_isolation=%s new_isolation=%s",
                self._active_isolation_id, isolation_id,
            )
        if self._active_isolation_id != isolation_id:
            with self._lock:
                self._first_tick_seen.clear()
        self._active_isolation_id = isolation_id
        self._active_isolation_record = dict(record)
        self._attach_market_tick_listener(record, isolation_id)

        for role, key, symbol in valid:
            if not self.enabled_st:
                continue
            for interval in self.supertrend_intervals:
                task_key = (isolation_id, role, "supertrend", key, interval)
                if task_key in self._tasks and not self._tasks[task_key].done():
                    continue
                coro = self._run_feed(isolation_id, trade_date, role, key, symbol or key, "supertrend", record, interval=interval)
                future = asyncio.run_coroutine_threadsafe(coro, self._loop)
                self._tasks[task_key] = future
                status_key = "|".join(str(part) for part in task_key)
                self._status[status_key] = {"state": "starting", "instrument_key": key, "interval": interval}
                logger.info(
                    "Supertrend worker scheduled | isolation=%s | role=%s | key=%s | interval=%s",
                    isolation_id, role, key, interval,
                )
        logger.info("Supertrend capture scheduled isolation=%s legs=%d intervals=%s", isolation_id, len(valid), self.supertrend_intervals)


    def _detach_market_tick_listener(self):
        feed, listener = self._market_feed, self._market_listener
        if feed is not None and listener is not None:
            try:
                feed.remove_message_listener(listener)
                logger.info("Sandbox market-tick listener detached | isolation=%s",
                            self._market_listener_isolation_id)
            except Exception:
                logger.exception("Could not detach sandbox market-tick listener")
        self._market_feed = None
        self._market_listener = None
        self._market_listener_isolation_id = None
        with self._lock:
            self._pending_monitor_keys.clear()
            self._first_tick_seen.clear()

    def _attach_market_tick_listener(self, record: dict, isolation_id: str):
        """Monitor the actual Upstox feed messages, not Supertrend candle frames."""
        if self._market_listener_isolation_id != isolation_id:
            self._detach_market_tick_listener()
        try:
            from jobs.daily_refresh import get_feed_service
            feed = get_feed_service()
            if feed is None:
                self._detach_market_tick_listener()
                logger.warning(
                    "Sandbox market-tick listener not attached: primary feed unavailable | isolation=%s",
                    isolation_id,
                )
                return

            if self._market_feed is feed and self._market_listener_isolation_id == isolation_id:
                return
            self._detach_market_tick_listener()

            keys = {
                str(record.get("instrument_key") or ""),
                str((record.get("opposite_leg") or {}).get("instrument_key") or ""),
            }
            keys.discard("")
            if not keys:
                logger.warning("Sandbox market-tick listener has no option keys | isolation=%s", isolation_id)
                return

            active_record = dict(record)

            def _on_market_message(feeds):
                if not isinstance(feeds, dict):
                    return
                for key in keys.intersection(feeds):
                    with self._lock:
                        first_tick = key not in self._first_tick_seen
                        self._first_tick_seen.add(key)
                        if key in self._pending_monitor_keys:
                            continue
                        self._pending_monitor_keys.add(key)
                    try:
                        health = feed.get_health()
                        instrument = (health.get("instruments") or {}).get(key) or {}
                        quote = {
                            "ltp": feed.get_ltp(key),
                            "stale": bool(instrument.get("stale", True)),
                            "age_seconds": instrument.get("age_seconds"),
                            "received_at": instrument.get("last_recv"),
                            "reason": (
                                "no_tick_received" if instrument.get("status") == "no_data"
                                else "stale_market_tick" if instrument.get("stale") is True
                                else None
                            ),
                        }
                        if first_tick:
                            logger.info(
                                "[SANDBOX-LTP] LIVE_TICK_RECEIVED | isolation=%s | key=%s | "
                                "ltp=%s | stale=%s | age=%s | received_at=%s",
                                isolation_id, key, quote["ltp"], quote["stale"],
                                quote["age_seconds"], quote["received_at"],
                            )
                        loop = self._loop
                        if loop is None or not loop.is_running():
                            with self._lock:
                                self._pending_monitor_keys.discard(key)
                            continue
                        coroutine = self._run_market_tick_monitor(active_record, key, quote)
                        try:
                            future = asyncio.run_coroutine_threadsafe(coroutine, loop)
                        except Exception:
                            coroutine.close()
                            raise
                        # Retrieve unexpected scheduling failures without blocking
                        # the Upstox feed callback thread.
                        future.add_done_callback(self._log_monitor_future)
                    except Exception:
                        with self._lock:
                            self._pending_monitor_keys.discard(key)
                        logger.exception(
                            "Could not dispatch sandbox market tick | key=%s | isolation=%s",
                            key, isolation_id,
                        )

            # Register the listener first so the first tick after subscribe is not lost.
            feed.add_message_listener(_on_market_message)
            self._market_feed = feed
            self._market_listener = _on_market_message
            self._market_listener_isolation_id = isolation_id

            # Startup restoration bypasses IsolationService's normal subscribe
            # call. Subscribe here as well; MarketFeedService.subscribe() is
            # idempotent, so the normal isolation path remains safe.
            newly_subscribed = feed.subscribe(sorted(keys))
            health = feed.get_health() or {}
            registered_keys = set((health.get("instruments") or {}).keys())
            missing_keys = keys - registered_keys
            logger.info(
                "[SANDBOX-LTP] OPTION_LEG_SUBSCRIPTION | isolation=%s | requested=%s | "
                "newly_subscribed=%s | registered=%s",
                isolation_id, sorted(keys), newly_subscribed, sorted(registered_keys.intersection(keys)),
            )
            if missing_keys:
                logger.error(
                    "[SANDBOX-LTP] OPTION_LEG_SUBSCRIPTION_INCOMPLETE | isolation=%s | "
                    "missing=%s | feed_running=%s",
                    isolation_id, sorted(missing_keys), health.get("running"),
                )
            logger.info(
                "Sandbox market-tick listener attached | isolation=%s | instruments=%s",
                isolation_id, sorted(keys),
            )
        except Exception:
            logger.exception("Sandbox market-tick listener setup failed | isolation=%s", isolation_id)

    async def _run_market_tick_monitor(self, record: dict, key: str, quote: dict):
        try:
            from sandbox_services.sandbox_order_execution_service import monitor_sandbox_order_tick
            await asyncio.to_thread(monitor_sandbox_order_tick, record, key, quote)
        except Exception:
            logger.exception("Sandbox market-tick exit evaluation failed | key=%s", key)
        finally:
            with self._lock:
                self._pending_monitor_keys.discard(key)

    @staticmethod
    def _log_monitor_future(future):
        try:
            future.result()
        except Exception:
            logger.exception("Sandbox market-tick monitor task failed")

    def _file_path(self, trade_date, role, key, indicator, interval=None):
        folder = self.root / indicator
        folder.mkdir(parents=True, exist_ok=True)
        suffix = f"_{interval}" if indicator == "supertrend" and interval and interval != "1m" else ""
        path = folder / f"{trade_date}_{role}_{_safe(key)}{suffix}.jsonl"
        # Create the daily capture file before the first WebSocket frame arrives.
        # An empty capture is now distinct from a missing path.
        path.touch(exist_ok=True)
        return path

    async def _run_feed(self, isolation_id, trade_date, role, key, symbol, indicator, isolation_record, interval=None):
        encoded = quote(key, safe="")
        if interval == "1m":
            url = f"{self.base_url}/ws/supertrend/{encoded}"
        else:
            url = f"{self.base_url}/ws/supertrend/interval/{interval}/{encoded}"
        task_key = "|".join(str(part) for part in (isolation_id, role, indicator, key, interval) if part)
        path = self._file_path(trade_date, role, key, indicator, interval=interval)
        backoff = ISOLATED_WS_INITIAL_BACKOFF_SECONDS
        while True:
            now = _now()
            if _session_closed(now, trade_date):
                self._status[task_key] = {"state": "session_closed", "file": str(path)}
                logger.info("Supertrend capture stopped at session boundary | role=%s key=%s interval=%s", role, key, interval)
                return
            if not _inside_session(now):
                self._status[task_key] = {"state": "outside_session", "file": str(path)}
                await asyncio.sleep(min(_until_session(now), 60))
                continue
            try:
                logger.info(
                    "%s WS connecting role=%s symbol=%s key=%s interval=%s endpoint=/ws/supertrend",
                    indicator.upper(), role, symbol, key, interval,
                )
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    connected_at = _now().isoformat()
                    self._status[task_key] = {
                        "state": "awaiting_data", "file": str(path),
                        "connected_at": connected_at,
                    }
                    logger.info(
                        "%s feed connected | role=%s | instrument=%s | key=%s | interval=%s | at=%s",
                        indicator.upper(), role, symbol, key, interval, connected_at,
                    )
                    backoff = ISOLATED_WS_INITIAL_BACKOFF_SECONDS
                    while True:
                        now = _now()
                        if _session_closed(now, trade_date):
                            self._status[task_key] = {"state": "session_closed", "file": str(path)}
                            logger.info("Supertrend WebSocket closed at 15:30 IST | role=%s key=%s interval=%s", role, key, interval)
                            return
                        close_at = now.replace(hour=15, minute=30, second=0, microsecond=0)
                        seconds_to_close = max(0.1, (close_at - now).total_seconds())
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=seconds_to_close)
                        except asyncio.TimeoutError:
                            self._status[task_key] = {"state": "session_closed", "file": str(path)}
                            logger.info("Supertrend WebSocket session timeout at 15:30 IST | role=%s key=%s interval=%s", role, key, interval)
                            return
                        received_at = _now().isoformat()
                        try:
                            if isinstance(raw, (bytes, bytearray)):
                                raw = raw.decode("utf-8")
                            payload = json.loads(raw)
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            logger.warning("%s WS received non-JSON frame key=%s interval=%s", indicator, key, interval)
                            continue
                        if not isinstance(payload, dict):
                            continue
                        body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
                        data_scope = body.get("data_scope") or payload.get("data_scope")
                        if self.require_today_scope and data_scope != "today_only":
                            logger.warning("%s frame rejected: data_scope=%s key=%s interval=%s", indicator.upper(), data_scope, key, interval)
                            continue
                        frame_interval = body.get("interval") or payload.get("interval")
                        if frame_interval and str(frame_interval).lower() != interval:
                            logger.warning("Supertrend interval mismatch expected=%s received=%s key=%s", interval, frame_interval, key)
                            continue
                        try:
                            from services.supertrend_snapshot_cache import update_supertrend_snapshot_cache
                            update_supertrend_snapshot_cache(key, payload, received_at, interval=interval)
                        except Exception:
                            logger.exception("Could not update Supertrend snapshot cache key=%s interval=%s", key, interval)

                        # Evaluate the pair after every accepted frame. The sandbox
                        # service reads both instruments' interval-specific caches,
                        # chooses the earliest confirmed signal once, and waits for
                        # a fresh live quote before saving a plan.
                        try:
                            from jobs.daily_refresh import get_feed_service
                            from sandbox_services.supertrend_signal_service import (
                                process_supertrend_signal_update,
                            )

                            def _live_quote(instrument_key):
                                market_feed = get_feed_service()
                                if market_feed is None:
                                    return {"ltp": None, "stale": True, "reason": "market_feed_unavailable"}
                                health = market_feed.get_health() or {}
                                instruments = health.get("instruments") or {}
                                instrument = instruments.get(instrument_key) or {}
                                ltp = market_feed.get_ltp(instrument_key)
                                reason = None
                                if instrument_key not in instruments:
                                    reason = "instrument_not_subscribed"
                                elif instrument.get("status") == "no_data" or ltp is None:
                                    reason = "no_tick_received"
                                elif instrument.get("stale") is True:
                                    reason = "stale_market_tick"
                                return {
                                    "ltp": ltp,
                                    "stale": bool(instrument.get("stale", True)),
                                    "age_seconds": instrument.get("age_seconds"),
                                    "received_at": instrument.get("last_recv"),
                                    "reason": reason,
                                }

                            outcome = await asyncio.to_thread(
                                process_supertrend_signal_update,
                                isolation_record, interval, _live_quote,
                            )
                            if outcome.get("state") not in {
                                "waiting_for_snapshot", "waiting_for_first_signal",
                                "waiting_for_live_entry_price", "already_processed",
                            }:
                                logger.info(
                                    "Sandbox signal evaluation | interval=%s | state=%s",
                                    interval, outcome.get("state"),
                                )
                        except Exception:
                            logger.exception(
                                "Sandbox Supertrend signal evaluation failed | key=%s interval=%s",
                                key, interval,
                            )
                        row = {
                            "received_at_ist": received_at,
                            "indicator": "supertrend",
                            "isolation_id": isolation_id,
                            "leg_role": role,
                            "instrument_key": key,
                            "trading_symbol": symbol,
                            "interval": interval,
                            "payload": payload,
                        }
                        await asyncio.to_thread(self._append_jsonl, path, row)
                        event = payload.get("event")
                        if event == "connection_ack":
                            logger.info(
                                "%s WS acknowledged | role=%s | instrument=%s | key=%s | interval=%s",
                                indicator.upper(), role, symbol, key, interval,
                            )
                        elif event == "snapshot":
                            logger.debug(
                                "%s WS initial snapshot received | role=%s | instrument=%s | key=%s | interval=%s",
                                indicator.upper(), role, symbol, key, interval,
                            )
                        self._status[task_key] = {
                            "state": "receiving", "file": str(path), "last_event": event,
                            "last_frame_at": received_at,
                        }
            except asyncio.CancelledError:
                self._status[task_key] = {"state": "stopped", "file": str(path)}
                raise
            except Exception as exc:
                self._status[task_key] = {"state": "reconnecting", "file": str(path), "error_type": type(exc).__name__}
                logger.warning("%s WS error role=%s key=%s interval=%s error_type=%s; retry=%ss",
                               indicator.upper(), role, key, interval, type(exc).__name__, backoff)
                if backoff == ISOLATED_WS_INITIAL_BACKOFF_SECONDS:
                    logger.warning(
                        "%s feed interrupted | role=%s | instrument=%s | key=%s | interval=%s | error_type=%s",
                        indicator.upper(), role, symbol, key, interval, type(exc).__name__,
                    )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, ISOLATED_WS_MAX_BACKOFF_SECONDS)

    @staticmethod
    def _append_jsonl(path: Path, row: dict):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    def status(self):
        return {
            "enabled": {"supertrend": self.enabled_st},
            "base_url": self.base_url,
            "supertrend_intervals": list(self.supertrend_intervals),
            "connections": dict(self._status),
            "sandbox_market_tick_listener": {
                "attached": self._market_listener is not None,
                "isolation_id": self._market_listener_isolation_id,
                "pending_instruments": sorted(self._pending_monitor_keys),
            },
        }

    def stop(self):
        self._detach_market_tick_listener()
        self._active_isolation_record = None
        if not self._loop or not self._loop.is_running():
            return
        async def cancel_all():
            # run_coroutine_threadsafe returns concurrent.futures.Future objects,
            # not asyncio Tasks; cancelling them propagates cancellation to the loop.
            for future in list(self._tasks.values()):
                future.cancel()
            await asyncio.sleep(0.1)
            self._tasks.clear()
        future = asyncio.run_coroutine_threadsafe(cancel_all(), self._loop)
        try:
            future.result(timeout=5)
        except Exception:
            logger.exception("Error stopping isolated SR/Supertrend feed clients")
        self._loop.call_soon_threadsafe(self._loop.stop)


_feed_manager = IsolatedFeedManager()


def start_isolated_feeds(record: dict) -> None:
    _feed_manager.start_isolation(record)


def get_isolated_feed_status() -> dict:
    return _feed_manager.status()


def stop_isolated_feeds() -> None:
    _feed_manager.stop()
