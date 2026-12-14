"""Market-session lifecycle guard for XM-TradeEdgePro.

The application may stay online 24/7, but the indicator engine is only
started inside its configured NSE session. Starting the engine performs
historical recovery, so this controller must gate the start itself rather
than merely filtering candles after recovery has already run.
"""
from __future__ import annotations

import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from core import config
from core.logger import get_logger

logger = get_logger(__file__)


class TradeEdgeSessionController:
    """Start/stop the multi-instrument engine at the configured session edges."""

    CHECK_INTERVAL_SECONDS = 5

    def __init__(self, engine) -> None:
        self.engine = engine
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lifecycle_lock = threading.RLock()

    def _now(self) -> datetime:
        return datetime.now(
            ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata"))
        )

    def _engine_active(self) -> bool:
        index = self.engine.index_engine
        controller = getattr(self.engine, "_controller_thread", None)
        return bool(
            index.ready
            or (index.worker and index.worker.is_alive())
            or self.engine.option_engines
            or (controller and controller.is_alive())
        )

    def _run(self) -> None:
        logger.info(
            "[tradeedge-session] controller running window=%s-%s timezone=%s",
            getattr(config, "TRADEEDGE_MARKET_START", "09:15"),
            getattr(config, "TRADEEDGE_MARKET_END", "15:30"),
            getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata"),
        )
        while not self._stop_event.is_set():
            try:
                now = self._now()
                enabled = bool(getattr(config, "TRADEEDGE_ENABLED", False))
                in_session = enabled and self.engine.index_engine.in_session(now)

                with self._lifecycle_lock:
                    if self._stop_event.is_set():
                        break
                    if in_session:
                        if not self.engine.index_engine.ready:
                            started = self.engine.start()
                            logger.info(
                                "[tradeedge-session] market open/start requested=%s status=%s time=%s",
                                started, self.engine.status().get("status"), now.isoformat(),
                            )
                    elif self._engine_active():
                        logger.info(
                            "[tradeedge-session] market closed; stopping XM-TradeEdgePro time=%s",
                            now.isoformat(),
                        )
                        self.engine.stop()
                    elif not enabled:
                        logger.debug("[tradeedge-session] engine disabled by TRADEEDGE_ENABLED")
            except Exception:
                logger.exception("[tradeedge-session] lifecycle check failed; engine remains fail-closed")

            self._stop_event.wait(self.CHECK_INTERVAL_SECONDS)

        logger.info("[tradeedge-session] controller thread stopped")

    def start(self) -> bool:
        if not getattr(config, "TRADEEDGE_ENABLED", False):
            logger.info("[tradeedge-session] disabled by TRADEEDGE_ENABLED=false")
            return False
        with self._lifecycle_lock:
            if self._thread and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="xm-tradeedge-session-controller",
                daemon=True,
            )
            self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=60)
        with self._lifecycle_lock:
            if thread and thread.is_alive():
                logger.error(
                    "[tradeedge-session] controller did not stop within 60 seconds"
                )
            if self._engine_active():
                self.engine.stop()
            self._thread = None
        logger.info("[tradeedge-session] controller stopped")


from services.tradeedge.engine import tradeedge_engine

tradeedge_session_controller = TradeEdgeSessionController(tradeedge_engine)
