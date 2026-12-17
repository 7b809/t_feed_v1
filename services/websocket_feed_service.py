"""Managed XM-TradeEdgePro and Supertrend WebSocket clients."""
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import quote
import websocket

from core.config import (
    EMA_WS_BASE_URL, SUPERTREND_INTERVAL, WEBSOCKET_RECONNECT_SECONDS,
    WEBSOCKET_RECEIVE_TIMEOUT_SECONDS, ISOLATED_STORAGE_FILE, TIMEZONE,
)
from core.logger import get_logger
from services.websocket_storage_service import get_symbol_storage

logger = get_logger(__name__)
INDEX_KEY = "NSE_INDEX|Nifty 50"
INDEX_SYMBOL = "NIFTY"

class WebSocketFeedManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._workers: dict[str, tuple[threading.Thread, threading.Event]] = {}
        self._ready_notified: set[str] = set()
        self._session_date: str | None = None

    def _feed_url(self, indicator: str, instrument_key: str) -> str:
        base = EMA_WS_BASE_URL.rstrip("/")
        encoded_key = quote(instrument_key, safe="")
        if indicator == "xm_tradeedgepro":
            return f"{base}/ws/xm-tradeedgepro/{encoded_key}"
        if instrument_key == INDEX_KEY:
            return f"{base}/ws/supertrend/interval/{SUPERTREND_INTERVAL}/index/{quote('NIFTY', safe='')}"
        # EMA service's instrument-scoped Supertrend route.
        return f"{base}/ws/supertrend/interval/{SUPERTREND_INTERVAL}/instrument/{encoded_key}"

    @staticmethod
    def _is_ready(indicator: str, payload: dict) -> bool:
        event = str(payload.get("event", "")).lower()
        status = str(payload.get("status", "")).lower()
        if event == "error":
            return False
        if indicator == "xm_tradeedgepro":
            return event == "feed_ready" and status == "connected"
        return (
            (event == "connection_ack" and status == "connected")
            or (event == "snapshot" and str(payload.get("feed_status", "")).lower() == "connected")
            or (event == "feed_ready" and status == "connected")
        )

    def _notify_ready_once(self, worker_key: str, indicator: str, symbol: str, instrument_key: str) -> None:
        notification_key = f"{worker_key}:{datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()}"
        with self._lock:
            if notification_key in self._ready_notified:
                return
        try:
            from services.telegram_service import TelegramService
            TelegramService().send_feed_ready(indicator, symbol, instrument_key)
            with self._lock:
                self._ready_notified.add(notification_key)
            logger.info("%s | Feed-ready Telegram notification sent", worker_key)
        except Exception:
            # Notification failures must not tear down a healthy feed.
            logger.exception("%s | Feed is ready but Telegram notification failed", worker_key)

    def _run_worker(self, worker_key: str, indicator: str, symbol: str, instrument_key: str, stop_event: threading.Event) -> None:
        storage = get_symbol_storage(symbol, instrument_key)
        url = self._feed_url(indicator, instrument_key)
        logger.info("%s | Feed worker started | url=%s | output=%s", worker_key, url, storage.path)
        while not stop_event.is_set():
            ws = None
            try:
                logger.info("%s | Connecting", worker_key)
                ws = websocket.create_connection(
                    url,
                    timeout=WEBSOCKET_RECEIVE_TIMEOUT_SECONDS,
                    enable_multithread=True,
                    suppress_origin=True,
                )
                storage.increment_connection(indicator)
                logger.info("%s | WebSocket handshake established; awaiting feed-ready event", worker_key)
                while not stop_event.is_set():
                    try:
                        raw = ws.recv()
                        if not raw:
                            raise ConnectionError("WebSocket closed by remote server")
                        try:
                            payload = json.loads(raw)
                        except json.JSONDecodeError:
                            payload = {"event": "raw_message", "message": str(raw)}
                            logger.warning("%s | Received non-JSON frame", worker_key)
                        if not isinstance(payload, dict):
                            payload = {"event": "raw_message", "data": payload}
                        event_name = str(payload.get("event", "unknown"))
                        storage.save(indicator, payload, event_name)
                        if event_name == "error":
                            logger.error("%s | Server feed error: %s", worker_key, payload.get("message", payload))
                        elif event_name == "connection_ack":
                            logger.info("%s | Connection acknowledgement: status=%s", worker_key, payload.get("status"))
                        elif event_name == "snapshot":
                            logger.info("%s | Initial snapshot received", worker_key)
                        elif event_name in ("feed_ready", "supertrend_signal", "signal"):
                            logger.info("%s | Event received: %s", worker_key, event_name)
                        if self._is_ready(indicator, payload):
                            self._notify_ready_once(worker_key, indicator, symbol, instrument_key)
                    except websocket.WebSocketTimeoutException:
                        try:
                            ws.ping("consumer-agent-keepalive")
                        except Exception as ping_error:
                            raise ConnectionError(f"WebSocket keepalive failed: {ping_error}") from ping_error
            except Exception as exc:
                if stop_event.is_set():
                    break
                logger.exception("%s | WebSocket disconnected; reconnecting in %ss: %s", worker_key, WEBSOCKET_RECONNECT_SECONDS, exc)
                try:
                    storage.save(indicator, {"event": "client_connection_error", "message": str(exc)}, "client_connection_error")
                except Exception:
                    logger.exception("%s | Could not persist connection error", worker_key)
                stop_event.wait(WEBSOCKET_RECONNECT_SECONDS)
            finally:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        logger.debug("%s | Error while closing socket", worker_key, exc_info=True)
        logger.info("%s | Feed worker stopped", worker_key)

    def start_for_isolation(self, isolation: dict) -> list[str]:
        today = datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()
        with self._lock:
            new_trading_day = self._session_date is not None and self._session_date != today
        if new_trading_day:
            logger.info("New trading date %s detected; restarting previous day's feed workers", today)
            self.stop_all()
        with self._lock:
            self._session_date = today
        instruments = [{"trading_symbol": INDEX_SYMBOL, "instrument_key": INDEX_KEY}]
        for side in ("CE", "PE"):
            item = isolation.get("instruments", {}).get(side)
            if item:
                instruments.append(item)
        started = []
        with self._lock:
            for item in instruments:
                symbol = item["trading_symbol"]
                instrument_key = item["instrument_key"]
                # Validate storage mapping before launching any workers for this symbol.
                get_symbol_storage(symbol, instrument_key)
                for indicator in ("xm_tradeedgepro", "supertrend"):
                    worker_key = f"{indicator}:{instrument_key}"
                    existing = self._workers.get(worker_key)
                    if existing and existing[0].is_alive():
                        started.append(worker_key)
                        continue
                    stop_event = threading.Event()
                    thread = threading.Thread(
                        target=self._run_worker,
                        args=(worker_key, indicator, symbol, instrument_key, stop_event),
                        name=f"feed-{indicator}-{symbol}"[:63],
                        daemon=True,
                    )
                    self._workers[worker_key] = (thread, stop_event)
                    thread.start()
                    started.append(worker_key)
                    logger.info("%s | Feed worker launched", worker_key)
        return started

    def stop_all(self) -> None:
        with self._lock:
            workers = list(self._workers.items())
            for _, (_, stop_event) in workers:
                stop_event.set()
            self._workers.clear()
            self._ready_notified.clear()
        for worker_key, (thread, _) in workers:
            thread.join(timeout=3)
            if thread.is_alive():
                logger.warning("%s | Worker did not stop within shutdown timeout", worker_key)

_feed_manager = WebSocketFeedManager()

def start_isolated_instrument_feeds(isolation: dict) -> list[str]:
    if not EMA_WS_BASE_URL:
        raise RuntimeError("EMA_WS_BASE_URL is not configured")
    return _feed_manager.start_for_isolation(isolation)

def resume_feeds_from_daily_isolation() -> list[str]:
    """Resume today's persisted feed set after an application process restart."""
    path: Path = ISOLATED_STORAGE_FILE
    if not path.exists():
        logger.info("No saved isolation file found; live feed resume skipped")
        return []
    try:
        with path.open("r", encoding="utf-8") as handle:
            isolation = json.load(handle)
        today = datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()
        if isolation.get("trading_date") != today:
            logger.info("Saved isolation belongs to %s; today's feed resume skipped", isolation.get("trading_date"))
            return []
        workers = start_isolated_instrument_feeds(isolation)
        logger.info("Resumed %s websocket feed workers from today's isolation file", len(workers))
        return workers
    except Exception:
        logger.exception("Could not resume websocket feeds from today's isolation file")
        return []

def stop_websocket_feeds() -> None:
    _feed_manager.stop_all()
