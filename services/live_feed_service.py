# services/live_feed_service.py
"""Upstox full-mode WebSocket manager.

Subscribes to every instrument in the registry, and for each incoming
feed extracts the 1-min candle and tick snapshot, then broadcasts to
UI clients.

SR integration + level isolation
--------------------------------
* On start, every subscribed instrument is registered with
  ``live_sr_levels_service``.
* The shared market-data WebSocket is gated to the configured weekday,
  non-holiday market session (09:00–15:45 IST by default). Outside that
  window it remains disconnected; the archive manager starts it at the
  next eligible session and stops it at the end of the window.
* Explicit chart overrides use a separate, temporary shared streamer with
  reference-counted instrument leases; they never open the global feed gate.
* A mid-session SR backfill runs BEFORE the streamer thread is spawned,
  so the dashboard has OR/SR levels immediately when the feed starts.
* Each tick is forwarded to ``live_sr_levels_service.on_tick`` so the
  SR engine builds 1-min candles and detects pivots.
* Every NIFTY / BANKNIFTY / MIDCPNIFTY / SENSEX index tick is forwarded
  to ``level_isolated_instrument_service.on_tick`` so the
  level-isolation engine can watch for R3 / S3 touches. Option ticks
  are ignored by the isolation engine.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, time as dt_time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from core.live_feed_archive_config import (
    INDEX_ARCHIVE_CONFIG,
    MARKET_FEED_START_HOUR, MARKET_FEED_START_MINUTE,
    MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE,
)

from core import config
from core.logger import get_logger
from services.instrument_registry import instrument_registry
from services.level_isolated_instrument_service import (
    CORE_INDEX_KEYS as LEVEL_ISOLATION_INDEX_KEYS,
    level_isolated_instrument_service,
)
from services.live_broadcast import live_broadcast
from services.live_sr_levels_service import live_sr_levels_service
from services.token_service import token_service

logger = get_logger(__file__)

DEFAULT_CORE_INSTRUMENTS = [
    ("NSE_INDEX|Nifty 50", "NIFTY 50"),
    ("NSE_INDEX|Nifty Bank", "NIFTY BANK"),
    ("NSE_INDEX|NIFTY MID SELECT", "NIFTY MID SELECT"),
    ("BSE_INDEX|SENSEX", "SENSEX"),
]


def _load_sdk():
    try:
        import upstox_client  # type: ignore
        return upstox_client
    except ImportError:
        return None


class LiveFeedService:
    def __init__(self) -> None:
        self._streamer = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._started_at: datetime | None = None
        self._last_tick_at: dict[str, datetime] = {}
        self._subscribed: list[str] = []
        self._loop = None
        self._last_health_log_time: float = 0.0
        self._latest_ltp: dict[str, float] = {}
        self._lifecycle_lock = threading.Lock()
        self._generation: int = 0
        self._feed_listeners = []
        self._feed_listener_lock = threading.Lock()
        self._market_day_cache: str | None = None
        self._market_day_allowed: bool | None = None
        # Temporary, reference-counted off-session chart leases. Each key
        # owns at most one dedicated Upstox streamer regardless of tab count.
        self._manual_override_lock = threading.RLock()
        self._manual_overrides: dict[str, int] = {}
        self._manual_override_thread: threading.Thread | None = None
        self._manual_override_stop: threading.Event | None = None
        self._manual_override_reconfigure = threading.Event()
        self._manual_override_streamer = None
        self._manual_override_max_instruments = 25

    def add_feed_listener(self, callback) -> None:
        """Register a synchronous raw-feed consumer on the shared socket."""
        with self._feed_listener_lock:
            if callback not in self._feed_listeners:
                self._feed_listeners.append(callback)

    def remove_feed_listener(self, callback) -> None:
        with self._feed_listener_lock:
            if callback in self._feed_listeners:
                self._feed_listeners.remove(callback)

    def _notify_feed_listeners(self, instrument_key, feed, current_ts=None):
        with self._feed_listener_lock:
            listeners = tuple(self._feed_listeners)
        for callback in listeners:
            try:
                callback(instrument_key, feed, current_ts)
            except Exception:
                logger.exception("Live-feed consumer failed for %s", instrument_key)

    def set_loop(self, loop) -> None:
        """Wire the worker service and its broadcast hub to the app loop."""
        self._loop = loop
        # Feed callbacks run on the Upstox worker thread. The broadcast
        # hub needs the FastAPI loop to forward those ticks to WebSocket
        # clients. Without this, publish_sync() silently drops every tick.
        live_broadcast.set_loop(loop)
        logger.info("[live-feed] asyncio loop wired to live broadcast hub")

    # ------------------------------------------------------------------ #
    # Subscription helpers                                               #
    # ------------------------------------------------------------------ #
    def _ensure_core_subscriptions(self) -> None:
        targets = [k for k, _ in DEFAULT_CORE_INSTRUMENTS]
        # Preserve every statically enabled archive index when start()
        # rebuilds the subscription list from the instrument registry.
        targets.extend(
            item["instrument_key"]
            for item in INDEX_ARCHIVE_CONFIG.values()
            if item.get("enabled") or item.get("mandatory")
        )
        if config.HEALTH_FEED_INSTRUMENT:
            targets.append(config.HEALTH_FEED_INSTRUMENT.strip())
        for target in targets:
            if not target:
                continue
            if not instrument_registry.get(target):
                symbol = target.split("|", 1)[-1]
                instrument_registry.register_adhoc(
                    target, trading_symbol=symbol,
                )
            if target not in self._subscribed:
                self._subscribed.append(target)
                logger.info(
                    "Core index feed [%s] ensured in subscription list.",
                    target,
                )

    def _register_all_with_sr_engine(self) -> None:
        if not config.LIVE_SR_ENABLED:
            return
        if not config.LIVE_SR_TRACK_ALL_INSTRUMENTS:
            logger.info(
                "[live-feed] SR track-all disabled — only level-filtered "
                "instruments will be tracked by live_sr_levels_service"
            )
            return
        try:
            entries: list[dict[str, Any]] = []
            for key in self._subscribed:
                entry = instrument_registry.get(key)
                if entry is not None:
                    entries.append(entry)
            live_sr_levels_service.register_all(entries)
            logger.info(
                "[live-feed] SR track-all: %d instrument(s) registered",
                len(entries),
            )
        except Exception:
            logger.exception("[live-feed] SR register_all failed")

    def _run_sr_backfill(self, reason: str) -> None:
        if not config.SR_BACKFILL_ENABLED:
            logger.info("[live-feed] SR backfill disabled by config")
            return

        try:
            from services.sr_backfill_service import sr_backfill_service
        except Exception:
            logger.exception(
                "[live-feed] sr_backfill_service import failed"
            )
            return

        should_run, skip_reason = sr_backfill_service.should_run()
        if not should_run:
            logger.info(
                "[live-feed] SR backfill skipped at feed-start — %s",
                skip_reason,
            )
            return

        try:
            entries: list[dict[str, Any]] = []
            for key in self._subscribed:
                entry = instrument_registry.get(key)
                if entry is not None:
                    entries.append(entry)
            sr_backfill_service.run(reason=reason, entries=entries)
        except Exception:
            logger.exception(
                "[live-feed] SR backfill failed; continuing without it"
            )

    # ------------------------------------------------------------------ #
    # Market-session gate                                                 #
    # ------------------------------------------------------------------ #
    def _market_session_open(self) -> bool:
        """Return the canonical weekday, non-holiday market-feed state."""
        return config.market_session_is_open()

    def is_market_session_open(self) -> bool:
        """Public session gate used by scheduled token refresh workflows."""
        return self._market_session_open()

    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive() and not self._stop.is_set())

    # ------------------------------------------------------------------ #
    # Lifecycle                                                          #
    # ------------------------------------------------------------------ #
    def start(self) -> bool:
        if not self._market_session_open():
            if self.is_running():
                logger.info("[live-feed] outside market window; stopping active feed")
                self.stop()
            logger.info(
                "[live-feed] idle — outside configured market window "
                "(weekdays %02d:%02d-%02d:%02d %s)",
                MARKET_FEED_START_HOUR, MARKET_FEED_START_MINUTE,
                MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE,
                getattr(config, "MARKET_TIMEZONE", "Asia/Kolkata"),
            )
            return False
        with self._lifecycle_lock:
            if self._thread and self._thread.is_alive():
                return True
            if not config.UPSTOX_WS_AUTO_START:
                logger.info("Live feed auto-start disabled by config")
                return False

            keys = list(instrument_registry.subscribe_keys())
            # Preserve ad-hoc subscriptions queued before the managed start
            # (for example, restored archive instruments).
            for pending_key in self._subscribed:
                if pending_key not in keys:
                    keys.append(pending_key)
            self._stop.clear()
            self._subscribed = list(keys)
            self._ensure_core_subscriptions()

            self._register_all_with_sr_engine()
            self._run_sr_backfill(reason="feed_start")

            self._generation += 1
            generation = self._generation

            self._thread = threading.Thread(
                target=self._run,
                args=(generation,),
                name="upstox-live-feed",
                daemon=True,
            )
            self._thread.start()
            self._started_at = datetime.now(timezone.utc)
            logger.info(
                "Live feed starting with %d instruments (generation=%d)",
                len(self._subscribed), generation,
            )
            return True

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop.set()
            self._generation += 1
            old_generation = self._generation - 1
            try:
                if self._streamer is not None:
                    self._streamer.disconnect()
            except Exception:
                logger.exception("Error disconnecting Upstox streamer")
            thread = self._thread
            if thread and thread.is_alive():
                thread.join(timeout=10)
                if thread.is_alive():
                    logger.warning(
                        "Live feed worker (generation=%d) did not exit "
                        "within 10s; orphaned.",
                        old_generation,
                    )
            self._thread = None
            logger.info("Live feed stopped")

    def restart(self, skip_sr_backfill: bool = False) -> bool:
        self.stop()
        time.sleep(1)
        if skip_sr_backfill:
            original = config.SR_BACKFILL_ENABLED
            config.SR_BACKFILL_ENABLED = False
            try:
                return self.start()
            finally:
                config.SR_BACKFILL_ENABLED = original
        return self.start()

    def is_subscribed(self, instrument_key: str) -> bool:
        key = str(instrument_key or "").strip()
        return key in self._subscribed

    # ------------------------------------------------------------------ #
    # Tab-scoped off-session chart overrides                            #
    # ------------------------------------------------------------------ #
    def acquire_manual_override(self, instrument_key: str) -> bool:
        """Acquire a temporary off-session lease for one chart instrument.

        Each browser tab has its own WebSocket lease. All active manual
        leases share one separate Upstox streamer, with a refcount per key.
        Changing the unique key set safely restarts that streamer with the
        new bounded subscription list.
        """
        key = str(instrument_key or "").strip()
        if not key or self._market_session_open():
            return False
        with self._manual_override_lock:
            if key in self._manual_overrides:
                self._manual_overrides[key] += 1
                logger.info(
                    "[manual-feed] lease acquired key=%s refs=%d",
                    key, self._manual_overrides[key],
                )
                return True
        if _load_sdk() is None:
            logger.error("[manual-feed] SDK unavailable; rejecting override for %s", key)
            return False
        try:
            if not token_service.get_access_token():
                logger.warning("[manual-feed] no access token; rejecting override for %s", key)
                return False
        except Exception:
            logger.exception("[manual-feed] token validation failed for %s", key)
            return False

        streamer_to_restart = None
        with self._manual_override_lock:
            # Another chart may have acquired this key while token validation
            # was in progress; share its lease instead of creating a duplicate.
            if key in self._manual_overrides:
                self._manual_overrides[key] += 1
                logger.info(
                    "[manual-feed] lease acquired key=%s refs=%d",
                    key, self._manual_overrides[key],
                )
                return True

            if len(self._manual_overrides) >= self._manual_override_max_instruments:
                logger.warning(
                    "[manual-feed] override capacity reached (%d); rejecting %s",
                    self._manual_override_max_instruments, key,
                )
                return False

            self._manual_overrides[key] = 1
            worker = self._manual_override_thread
            previous_stop = self._manual_override_stop
            if (
                worker is None
                or not worker.is_alive()
                or (previous_stop is not None and previous_stop.is_set())
            ):
                stop_event = threading.Event()
                self._manual_override_stop = stop_event
                worker = threading.Thread(
                    target=self._run_manual_overrides,
                    args=(stop_event,),
                    name="manual-upstox-feed",
                    daemon=True,
                )
                self._manual_override_thread = worker
                try:
                    worker.start()
                except Exception:
                    self._manual_overrides.pop(key, None)
                    self._manual_override_thread = None
                    self._manual_override_stop = None
                    logger.exception("[manual-feed] failed to start worker")
                    return False
            else:
                # The worker snapshots all keys when it creates its streamer.
                # Force a clean rebuild if a new key arrived after that snapshot.
                streamer_to_restart = self._manual_override_streamer
                self._manual_override_reconfigure.set()

        if streamer_to_restart is not None:
            try:
                streamer_to_restart.disconnect()
            except Exception:
                logger.exception("[manual-feed] streamer reconfigure disconnect failed")
        logger.info("[manual-feed] lease acquired key=%s", key)
        return True

    def release_manual_override(self, instrument_key: str) -> None:
        """Release one chart lease; stop/rebuild upstream only when required."""
        key = str(instrument_key or "").strip()
        if not key:
            return

        streamer_to_restart = None
        with self._manual_override_lock:
            refs = self._manual_overrides.get(key)
            if refs is None:
                return
            if refs > 1:
                self._manual_overrides[key] = refs - 1
                logger.info(
                    "[manual-feed] lease released key=%s refs=%d",
                    key, refs - 1,
                )
                return

            self._manual_overrides.pop(key, None)
            streamer_to_restart = self._manual_override_streamer
            self._manual_override_reconfigure.set()
            if not self._manual_overrides and self._manual_override_stop is not None:
                self._manual_override_stop.set()

        if streamer_to_restart is not None:
            try:
                streamer_to_restart.disconnect()
            except Exception:
                logger.exception("[manual-feed] disconnect/reconfigure failed for %s", key)
        logger.info("[manual-feed] lease released key=%s", key)

    def _run_manual_overrides(self, stop_event: threading.Event) -> None:
        """Run one bounded upstream streamer for all active off-session leases."""
        sdk = _load_sdk()
        if sdk is None:
            logger.error("[manual-feed] upstox_client unavailable")
            return

        try:
            while not stop_event.is_set():
                if self._market_session_open():
                    stop_event.wait(1.0)
                    continue

                streamer = None
                try:
                    token = token_service.get_access_token()
                    if not token:
                        raise RuntimeError("No Upstox access token available for manual feed")
                    configuration = sdk.Configuration()
                    configuration.access_token = token
                    client = sdk.ApiClient(configuration)

                    # Snapshot keys and publish the streamer atomically so a
                    # concurrent acquire/release can request a safe rebuild.
                    with self._manual_override_lock:
                        if stop_event.is_set() or not self._manual_overrides:
                            break
                        keys = list(self._manual_overrides)
                        streamer = sdk.MarketDataStreamerV3(
                            client, keys, config.UPSTOX_WS_MODE,
                        )
                        self._manual_override_streamer = streamer
                        self._manual_override_reconfigure.clear()

                    def _on_manual_message(message: Any) -> None:
                        try:
                            self._handle_feed(message)
                        except Exception:
                            logger.exception("[manual-feed] tick handler failed")

                    streamer.on("message", _on_manual_message)
                    streamer.on(
                        "error",
                        lambda message: logger.warning(
                            "[manual-feed] Upstox error: %s", message,
                        ),
                    )
                    streamer.on(
                        "close",
                        lambda *args, **kwargs: logger.info(
                            "[manual-feed] Upstox streamer closed",
                        ),
                    )
                    try:
                        streamer.auto_reconnect(
                            True,
                            config.UPSTOX_WS_RECONNECT_INTERVAL,
                            config.UPSTOX_WS_MAX_RETRIES or 0,
                        )
                    except Exception:
                        logger.exception("[manual-feed] auto-reconnect setup failed")

                    logger.info(
                        "[manual-feed] connecting shared override stream "
                        "instruments=%d mode=%s",
                        len(keys), config.UPSTOX_WS_MODE,
                    )
                    market_guard_stop = threading.Event()

                    def _stop_at_market_open() -> None:
                        announced = False
                        while not market_guard_stop.wait(1.0):
                            if self._market_session_open():
                                if not announced:
                                    logger.info(
                                        "[manual-feed] market session opened; "
                                        "stopping off-session upstream stream"
                                    )
                                    announced = True
                                # Repeat while the session is open to cover the
                                # narrow race where connect() starts just after
                                # the first disconnect call.
                                try:
                                    streamer.disconnect()
                                except Exception:
                                    logger.debug(
                                        "[manual-feed] market-open disconnect "
                                        "already closed or unavailable",
                                        exc_info=True,
                                    )
                            else:
                                announced = False

                    market_guard = threading.Thread(
                        target=_stop_at_market_open,
                        name="manual-feed-market-guard",
                        daemon=True,
                    )
                    market_guard.start()
                    try:
                        streamer.connect()
                    finally:
                        market_guard_stop.set()
                        market_guard.join(timeout=2)
                    self._manual_override_reconfigure.wait(
                        max(1, config.UPSTOX_WS_RECONNECT_INTERVAL)
                    )
                except Exception:
                    logger.exception("[manual-feed] upstream worker failed; retrying")
                    self._manual_override_reconfigure.wait(
                        max(1, config.UPSTOX_WS_RECONNECT_INTERVAL)
                    )
                finally:
                    if streamer is not None:
                        try:
                            streamer.disconnect()
                        except Exception:
                            logger.debug(
                                "[manual-feed] streamer cleanup failed",
                                exc_info=True,
                            )
                    with self._manual_override_lock:
                        if self._manual_override_streamer is streamer:
                            self._manual_override_streamer = None
                    self._manual_override_reconfigure.clear()
        finally:
            with self._manual_override_lock:
                if self._manual_override_stop is stop_event:
                    self._manual_override_streamer = None
                    self._manual_override_thread = None
                    self._manual_override_stop = None
            logger.info("[manual-feed] shared override worker exited")

    # LTP cache                                                          #
    # ------------------------------------------------------------------ #
    def get_latest_ltp(self, instrument_key: str) -> float | None:
        return self._latest_ltp.get(str(instrument_key or "").strip())

    def get_latest_ltp_snapshot(self, limit: int = 50) -> dict[str, float]:
        if not self._latest_ltp:
            return {}
        if limit and limit > 0:
            items = list(self._latest_ltp.items())[:limit]
            return dict(items)
        return dict(self._latest_ltp)

    def subscribe_instrument(self, instrument_key: str) -> bool:
        key = str(instrument_key or "").strip()
        if not key:
            return False
        if key in self._subscribed:
            return True
        with self._lifecycle_lock:
            if key in self._subscribed:
                return True
            self._subscribed.append(key)

            if not self._market_session_open():
                logger.info(
                    "[live-feed] subscription queued while idle: %s",
                    key,
                )
                return True

            if (
                config.LIVE_SR_ENABLED
                and config.LIVE_SR_TRACK_ALL_INSTRUMENTS
            ):
                try:
                    entry = instrument_registry.get(key)
                    if entry is not None:
                        live_sr_levels_service.register_instrument(entry)
                except Exception:
                    logger.exception(
                        "[live-feed] SR register on subscribe failed for %s",
                        key,
                    )

            streamer = self._streamer
            if streamer is None or not (self._thread and self._thread.is_alive()):
                # Do not create a partial feed worker from a subscription
                # callback. The session manager calls start(), which rebuilds
                # the complete registry + configured-index subscription set.
                logger.info(
                    "[live-feed] queued subscription until managed feed start: %s",
                    key,
                )
                return True
            try:
                streamer.subscribe([key], config.UPSTOX_WS_MODE)
                logger.info("Subscribed on demand: %s", key)
                return True
            except Exception:
                # Do not leave a failed key marked as subscribed: archive
                # selection retries must be able to attempt it again.
                if key in self._subscribed:
                    self._subscribed.remove(key)
                logger.exception("Streamer.subscribe failed for %s", key)
                return False

    # ------------------------------------------------------------------ #
    # Worker loop                                                        #
    # ------------------------------------------------------------------ #
    def _run(self, generation: int) -> None:
        sdk = _load_sdk()
        if sdk is None:
            logger.error("upstox_client is not installed; live feed disabled")
            return
        while not self._stop.is_set() and generation == self._generation:
            if not self._market_session_open():
                logger.info(
                    "[live-feed] worker reached market-window boundary; "
                    "remaining disconnected until the next eligible session"
                )
                break
            try:
                self._connect_and_listen(sdk, generation)
            except Exception:
                logger.exception("Live feed crashed; will retry")
            if (
                self._stop.is_set()
                or generation != self._generation
                or not self._market_session_open()
            ):
                break
            logger.info(
                "Reconnecting live feed in %ds",
                config.UPSTOX_WS_RECONNECT_INTERVAL,
            )
            self._stop.wait(config.UPSTOX_WS_RECONNECT_INTERVAL)

    def _connect_and_listen(self, sdk, generation: int) -> None:
        token = token_service.get_access_token()
        if not token:
            raise RuntimeError("No Upstox access token available for live feed")
        self._ensure_core_subscriptions()
        configuration = sdk.Configuration()
        configuration.access_token = token
        client = sdk.ApiClient(configuration)
        streamer = sdk.MarketDataStreamerV3(
            client, list(self._subscribed), config.UPSTOX_WS_MODE,
        )
        self._streamer = streamer

        def on_message(message: Any) -> None:
            try:
                self._handle_feed(message)
            except Exception:
                logger.exception("Error handling live feed message")

        def on_error(message: Any) -> None:
            logger.warning("Upstox feed error: %s", message)

        def on_close(*args, **kwargs) -> None:
            logger.info(
                "Upstox feed closed: args=%s kwargs=%s", args, kwargs,
            )

        streamer.on("message", on_message)
        streamer.on("error", on_error)
        streamer.on("close", on_close)
        try:
            streamer.auto_reconnect(
                True,
                config.UPSTOX_WS_RECONNECT_INTERVAL,
                config.UPSTOX_WS_MAX_RETRIES or 0,
            )
        except Exception:
            logger.exception("auto_reconnect configuration failed")
        logger.info(
            "Connecting live feed mode=%s instruments=%d generation=%d",
            config.UPSTOX_WS_MODE, len(self._subscribed), generation,
        )
        streamer.connect()
        while (
            not self._stop.is_set()
            and generation == self._generation
            and self._market_session_open()
        ):
            time.sleep(0.5)
        try:
            streamer.disconnect()
        except Exception:
            logger.exception("Error disconnecting live feed")

    # ------------------------------------------------------------------ #
    # Feed handling                                                      #
    # ------------------------------------------------------------------ #
    def _handle_feed(self, message: Any) -> None:
        payload = (
            message if isinstance(message, dict) else getattr(message, "data", None)
        )
        if not isinstance(payload, dict):
            return
        feeds = payload.get("feeds") or {}
        if not isinstance(feeds, dict):
            return

        current_ts = payload.get("currentTs")
        for instrument_key, feed in feeds.items():
            self._notify_feed_listeners(instrument_key, feed, current_ts)
            entry = instrument_registry.get(instrument_key)
            if entry is None:
                entry = instrument_registry.register_adhoc(instrument_key)

            tick = self._extract_tick(feed)
            if tick is None:
                continue

            self._last_tick_at[instrument_key] = datetime.now(timezone.utc)
            ltp = tick.get("ltp")
            if ltp is not None:
                try:
                    self._latest_ltp[instrument_key] = float(ltp)
                except (TypeError, ValueError):
                    pass

            if (
                config.HEALTH_FEED_LOG
                and instrument_key == config.HEALTH_FEED_INSTRUMENT
            ):
                now = time.monotonic()
                interval_seconds = config.HEALTH_FEED_INSTRUMENT_INTERVAL * 60
                if (now - self._last_health_log_time) >= interval_seconds:
                    self._last_health_log_time = now
                    candle_1m = tick.get("candle_1m") or {}
                    logger.info(
                        "[HEALTH FEED] instrument=%s | ltp=%s | "
                        "prev_close=%s | 1m_ohlc=(O:%s H:%s L:%s C:%s) | "
                        "vol=%s (interval=%dm)",
                        instrument_key,
                        tick.get("ltp"),
                        tick.get("prev_close"),
                        candle_1m.get("open"),
                        candle_1m.get("high"),
                        candle_1m.get("low"),
                        candle_1m.get("close"),
                        tick.get("volume"),
                        config.HEALTH_FEED_INSTRUMENT_INTERVAL,
                    )

            if config.LIVE_SR_ENABLED:
                try:
                    live_sr_levels_service.on_tick(
                        instrument_key, entry, tick,
                    )
                except Exception:
                    logger.exception(
                        "[live-feed] SR on_tick failed for %s",
                        instrument_key,
                    )

            # --- LEVEL ISOLATION HOOK --------------------------------- #
            # Only monitored index ticks are relevant; the service
            # ignores everything else internally, but the explicit key
            # gate here avoids the call overhead on ~165 option ticks.
            if (
                config.LEVEL_ISOLATION_ENABLED
                and instrument_key in LEVEL_ISOLATION_INDEX_KEYS
                and ltp is not None
            ):
                try:
                    level_isolated_instrument_service.on_tick(
                        instrument_key, ltp,
                    )
                except Exception:
                    logger.exception(
                        "[live-feed] level isolation on_tick failed for %s",
                        instrument_key,
                    )
            # --------------------------------------------------------- #

            self._publish_feed_snapshot(entry, tick)

    def _extract_tick(self, feed: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(feed, dict):
            return None
        ff = feed.get("fullFeed") or feed.get("ff") or {}
        oc = feed.get("oc") or {}
        market_ff = feed.get("marketFF") or ff.get("marketFF") or {}
        index_ff = feed.get("indexFF") or ff.get("indexFF") or {}
        market_level = feed.get("marketLevel") or ff.get("marketLevel") or {}

        ltpc = (
            feed.get("ltpc") or ff.get("ltpc") or index_ff.get("ltpc")
            or market_ff.get("ltpc") or oc.get("ltpc") or {}
        )
        ltp = self._flt(
            ltpc.get("ltp") or feed.get("ltp") or market_ff.get("ltp")
        )
        prev_close = self._flt(
            ltpc.get("cp") or feed.get("cp") or feed.get("prev_close")
        )

        candle_1m = None
        market_ohlc = (
            index_ff.get("marketOHLC") or market_ff.get("marketOHLC")
            or ff.get("marketOHLC") or feed.get("marketOHLC") or {}
        )
        ohlc_list = market_ohlc.get("ohlc")
        ohlc_vol = None
        if isinstance(ohlc_list, list):
            for item in ohlc_list:
                if isinstance(item, dict):
                    if str(item.get("interval")) == "I1":
                        candle_1m = item
                    elif str(item.get("interval")).lower() in ("1d", "d"):
                        ohlc_vol = self._flt(
                            item.get("volume") or item.get("vol")
                        )

        efd = (
            feed.get("eFeedDetails") or ff.get("eFeedDetails")
            or market_ff.get("eFeedDetails") or oc.get("eFeedDetails") or {}
        )
        volume = self._flt(
            efd.get("vtt") or market_level.get("vtt")
            or feed.get("vtt") or feed.get("volume")
            or market_ff.get("volume") or ohlc_vol
            or (candle_1m.get("volume") if isinstance(candle_1m, dict) else None)
        )

        if ltp is None and candle_1m is None:
            return None

        return {
            "ltp": ltp,
            "volume": volume,
            "candle_1m": candle_1m,
            "prev_close": prev_close,
            "ltt": ltpc.get("ltt"),
        }

    @staticmethod
    def _flt(value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _publish_feed_snapshot(
        self, entry: dict[str, Any], tick: dict[str, Any],
    ) -> None:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "ltp": tick.get("ltp"),
            "prev_close": tick.get("prev_close"),
            "volume": tick.get("volume"),
            "candle_1m": tick.get("candle_1m"),
            "underlying": entry.get("underlying"),
            "strike_price": entry.get("strike_price"),
            "strike_type": entry.get("strike_type"),
        }
        try:
            live_broadcast.publish_sync("feed", entry, payload)
        except Exception:
            logger.exception("Failed to publish feed snapshot")

    def status(self) -> dict[str, Any]:
        with self._manual_override_lock:
            manual_override_instruments = len(self._manual_overrides)
            manual_override_clients = sum(self._manual_overrides.values())
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "mode": config.UPSTOX_WS_MODE,
            "instrument_count": len(self._subscribed),
            "manual_override_instrument_count": manual_override_instruments,
            "manual_override_client_count": manual_override_clients,
            "ltp_cached": len(self._latest_ltp),
            "generation": self._generation,
            "started_at": (
                self._started_at.isoformat() if self._started_at else None
            ),
            "last_tick_at": {
                k: v.isoformat()
                for k, v in list(self._last_tick_at.items())[:50]
            },
        }


live_feed_service = LiveFeedService()