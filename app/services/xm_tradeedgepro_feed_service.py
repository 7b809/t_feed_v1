"""Historical + confirmed live XM-TradeEdgePro signal feed."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.config import INDEX_METADATA, Settings
from app.services.feed_broadcaster import FeedBroadcaster
from app.services.instrument_store import InstrumentStore, InstrumentStoreError
from app.services.upstox_client_service import UpstoxError, UpstoxService
from app.services.xm_tradeedgepro_calculator import calculate_tradeedge_signals, contract_type_for, parse_ts
from app.utils.time_utils import is_market_candle, is_market_open, seconds_until_market_open
from app.services.xm_tradeedgepro_state_store import XmTradeEdgeProStateStore

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


class XmTradeEdgeProError(RuntimeError):
    """Raised for invalid instrument requests or feed initialization failures."""


def _now_ist() -> datetime:
    return datetime.now(IST)


def _signal_identity(signal: dict[str, Any]) -> tuple[str, str]:
    return str(signal.get("timestamp_iso")), str(signal.get("signal"))


class XmTradeEdgeProFeedService:
    def __init__(
        self, config: Settings, broadcaster: FeedBroadcaster,
        instruments: InstrumentStore, upstox: UpstoxService,
        state_store: XmTradeEdgeProStateStore,
    ) -> None:
        self.config = config
        self.broadcaster = broadcaster
        self.instruments = instruments
        self.upstox = upstox
        self.state_store = state_store
        self._runtime: dict[str, dict[str, Any]] = {}
        self._subscribed: set[str] = set()
        self._managed_index_keys: set[str] = set(INDEX_METADATA)
        # Number of connected WebSocket clients holding each instrument feed.
        self._subscriber_refs: dict[str, int] = defaultdict(int)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._semaphore = asyncio.Semaphore(max(1, config.xm_tradeedgepro_max_workers))
        self._live_task: asyncio.Task | None = None
        self._cycle_number = 0
        self._last_cycle_at: datetime | None = None

    def _persist_runtime(self, instrument_key: str, runtime: dict[str, Any]) -> None:
        try:
            self.state_store.save(instrument_key, runtime.get("meta") or {}, runtime)
        except Exception:
            logger.exception("XM-TradeEdgePro state persistence failed instrument=%s", instrument_key)

    async def bootstrap_indexes(self) -> None:
        """Warm and persist all four canonical indexes without requiring a browser client."""
        if not self.config.xm_tradeedgepro_enabled:
            logger.info("XM-TradeEdgePro disabled; canonical index bootstrap skipped")
            return
        self.state_store.ensure_index_directories()
        bootstrap_started = _now_ist()
        logger.info(
            "XM-TradeEdgePro index bootstrap started indexes=%d",
            len(INDEX_METADATA),
        )

        failures: list[tuple[str, Exception]] = []

        async def warm_index(key: str, meta: dict[str, Any]) -> None:
            try:
                runtime = await self._build_runtime(key, dict(meta))
                async with self._locks[key]:
                    self._runtime[key] = runtime
                    self._subscribed.add(key)
                if self.config.verbose_logging:
                    logger.info("XM-TradeEdgePro canonical index ready index=%s signals=%d",
                                meta.get("canonical"), len(runtime.get("signals") or []))
            except Exception as exc:
                failures.append((key, exc))
                logger.exception("XM-TradeEdgePro canonical index bootstrap failed instrument=%s", key)

        await asyncio.gather(*(warm_index(key, meta) for key, meta in INDEX_METADATA.items()))
        logger.info(
            "XM-TradeEdgePro index bootstrap complete indexes=%d failed=%d duration=%.2fs",
            len(INDEX_METADATA), len(failures),
            (_now_ist() - bootstrap_started).total_seconds(),
        )
        if failures:
            failed = ", ".join(key for key, _ in failures)
            raise XmTradeEdgeProError(
                f"Mandatory XM-TradeEdgePro index bootstrap failed for: {failed}"
            )
        if self._subscribed and (self._live_task is None or self._live_task.done()):
            self._live_task = asyncio.create_task(self._live_loop(), name="xm-tradeedgepro-live-loop")

    def _metadata(self, instrument_key: str) -> dict[str, Any]:
        """Resolve exact catalog keys and case-insensitive canonical index aliases."""
        try:
            meta = self.instruments.get(instrument_key)
            if meta:
                return meta
            wanted = instrument_key.casefold()
            for catalog_key, catalog_meta in self.instruments.all().items():
                if catalog_key.casefold() == wanted:
                    return dict(catalog_meta)
            for catalog_key, catalog_meta in INDEX_METADATA.items():
                if catalog_key.casefold() == wanted:
                    return dict(catalog_meta)
        except InstrumentStoreError as exc:
            raise XmTradeEdgeProError(str(exc)) from exc
        raise XmTradeEdgeProError(
            f"Instrument {instrument_key!r} was not found in the instrument catalog"
        )

    @staticmethod
    def _merge_candles(*collections: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for collection in collections:
            for candle in collection or []:
                timestamp = candle.get("timestamp")
                if timestamp is not None:
                    # Later collections win: today's intraday candle replaces a
                    # duplicate historical row if the provider returns one.
                    merged[str(timestamp)] = candle
        return sorted(merged.values(), key=lambda item: str(item.get("timestamp")))

    @staticmethod
    def _confirmed_candles(
        candles: list[dict[str, Any]], now: datetime, config=None,
    ) -> list[dict[str, Any]]:
        confirmed: list[dict[str, Any]] = []
        for candle in candles:
            timestamp = parse_ts(candle.get("timestamp"))
            if timestamp is None:
                continue
            # Upstox timestamps identify the candle open. Only use a candle
            # after its complete one-minute interval has elapsed.
            local_ts = timestamp.astimezone(IST) if timestamp.tzinfo else timestamp.replace(tzinfo=IST)
            if (local_ts + timedelta(minutes=1) <= now
                    and (config is None or is_market_candle(local_ts, 1, config))):
                confirmed.append(candle)
        return confirmed

    async def _fetch_history(self, instrument_key: str, today: date) -> list[dict]:
        first_day = today - timedelta(days=self.config.xm_tradeedgepro_warmup_days)
        last_day = today - timedelta(days=1)
        if first_day > last_day:
            return []

        collected: list[dict] = []
        cursor = first_day
        while cursor <= last_day:
            batch_end = min(cursor + timedelta(days=6), last_day)
            async with self._semaphore:
                batch = await asyncio.wait_for(
                    asyncio.to_thread(
                        self.upstox.historical_minutes,
                        instrument_key,
                        cursor.isoformat(),
                        batch_end.isoformat(),
                        1,
                    ),
                    timeout=self.config.xm_tradeedgepro_fetch_timeout_seconds,
                )
            collected.extend(batch)
            if self.config.verbose_logging:
                logger.info(
                    "XM-TradeEdgePro history batch fetched instrument=%s range=%s..%s candles=%d first_ts=%s last_ts=%s",
                    instrument_key, cursor.isoformat(), batch_end.isoformat(), len(batch),
                    batch[0].get("timestamp") if batch else None,
                    batch[-1].get("timestamp") if batch else None,
                )
            cursor = batch_end + timedelta(days=1)
        return collected

    async def _fetch_intraday(self, instrument_key: str) -> list[dict]:
        async with self._semaphore:
            return await asyncio.wait_for(
                asyncio.to_thread(self.upstox.intraday_minutes, instrument_key, 1),
                timeout=self.config.xm_tradeedgepro_fetch_timeout_seconds,
            )

    async def _build_runtime(
        self, instrument_key: str, meta: dict[str, Any],
        intraday: list[dict[str, Any]] | None = None,
    ) -> dict:
        now = _now_ist()
        today = now.date()
        history = await self._fetch_history(instrument_key, today)
        if intraday is None:
            intraday = await self._fetch_intraday(instrument_key)
        candles = self._confirmed_candles(
            self._merge_candles(history, intraday), now, self.config
        )
        if not candles:
            raise XmTradeEdgeProError(
                f"No completed historical/intraday candles available for {instrument_key}"
            )
        signals, state = calculate_tradeedge_signals(
            candles, instrument_key, meta, today
        )
        runtime = {
            "meta": meta,
            "history": history,
            "candles": candles,
            "signals": signals,
            "state": state,
            "today_ist_date": today.isoformat(),
            "updated_at": now.isoformat(),
        }
        self._persist_runtime(instrument_key, runtime)
        if self.config.verbose_logging:
            logger.info(
                "XM-TradeEdgePro warmup instrument complete instrument=%s history=%d confirmed=%d "
                "total_signals=%d today_signals=%d history_last_ts=%s intraday_last_ts=%s last_ts=%s",
                instrument_key, len(history), len(candles), len(signals),
                state.get("today_signal_count", 0),
                history[-1].get("timestamp") if history else None,
                intraday[-1].get("timestamp") if intraday else None,
                state.get("last_ts"),
            )
        return runtime

    async def subscribe(self, instrument_key: str) -> dict[str, Any]:
        key = (instrument_key or "").strip()
        if not self.config.xm_tradeedgepro_enabled:
            raise XmTradeEdgeProError("XM-TradeEdgePro is disabled (XM_TRADEEDGEPRO_ENABLED=false)")
        if not key or "|" not in key:
            raise XmTradeEdgeProError("instrument_key must be a direct Upstox key, e.g. NSE_FO|52791")
        meta = self._metadata(key)
        async with self._locks[key]:
            runtime = self._runtime.get(key)
            today = _now_ist().date().isoformat()
            if runtime is None or runtime.get("today_ist_date") != today:
                try:
                    runtime = await self._build_runtime(key, meta)
                except (UpstoxError, asyncio.TimeoutError, ValueError) as exc:
                    logger.exception("XM-TradeEdgePro warmup failed for %s", key)
                    raise XmTradeEdgeProError(f"Feed warmup failed: {exc}") from exc
                self._runtime[key] = runtime
            self._subscribed.add(key)
            self._subscriber_refs[key] += 1

        if self._live_task is None or self._live_task.done():
            self._live_task = asyncio.create_task(
                self._live_loop(), name="xm-tradeedgepro-live-loop"
            )
        return {
            "instrument": key,
            "status": "subscribed",
            "channel": self._channel(key),
            "indicator": "xm_tradeedgepro",
            "today_ist_date": today,
        }

    async def unsubscribe(self, instrument_key: str) -> bool:
        """Release one client reference; keep the shared processor for other clients."""
        key = (instrument_key or "").strip()
        async with self._locks[key]:
            current = self._subscriber_refs.get(key, 0)
            if current > 1:
                self._subscriber_refs[key] = current - 1
                logger.info(
                    "XM-TradeEdgePro client released instrument=%s remaining_clients=%d",
                    key, current - 1,
                )
                return True
            self._subscriber_refs.pop(key, None)
            if key not in self._managed_index_keys:
                self._subscribed.discard(key)
                self._runtime.pop(key, None)
                logger.info("XM-TradeEdgePro instrument feed released instrument=%s", key)
            else:
                logger.info("XM-TradeEdgePro client released; canonical index feed remains active instrument=%s", key)
        return True

    async def _live_loop(self) -> None:
        logger.info(
            "XM-TradeEdgePro live loop started poll=%ss warmup_days=%d",
            self.config.xm_tradeedgepro_poll_seconds,
            self.config.xm_tradeedgepro_warmup_days,
        )
        try:
            while True:
                await asyncio.sleep(self.config.xm_tradeedgepro_poll_seconds)
                now = _now_ist()
                if not is_market_open(now, self.config):
                    await asyncio.sleep(min(60.0, seconds_until_market_open(now, self.config)))
                    continue
                try:
                    await self._run_cycle()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("XM-TradeEdgePro live cycle crashed; next cycle will retry")
        except asyncio.CancelledError:
            logger.info("XM-TradeEdgePro live loop cancelled")
            raise

    async def _run_cycle(self) -> None:
        if not is_market_open(_now_ist(), self.config):
            logger.debug("XM-TradeEdgePro cycle skipped outside configured market session")
            return
        keys = sorted(self._subscribed)
        if not keys:
            return
        self._cycle_number += 1
        self._last_cycle_at = _now_ist()
        logger.info(
            "XM-TradeEdgePro cycle=%d started instruments=%d",
            self._cycle_number, len(keys),
        )
        results = await asyncio.gather(
            *(self._poll_instrument(key) for key in keys),
            return_exceptions=True,
        )
        ok = failed = emitted = 0
        for key, result in zip(keys, results):
            if isinstance(result, BaseException):
                failed += 1
                logger.error(
                    "XM-TradeEdgePro poll failed instrument=%s error=%s",
                    key, str(result)[:300],
                    exc_info=(type(result), result, result.__traceback__),
                )
                continue
            ok += 1
            for payload in result:
                if self.config.verbose_logging:
                    logger.info(
                        "XM-TradeEdgePro signal_generated instrument=%s trade_id=%s signal=%s side=%s "
                        "signal_no=%s timestamp=%s entry=%s stop=%s targets=%s/%s/%s",
                        key, payload.get("trade_id"), payload.get("signal"), payload.get("side"),
                        payload.get("signal_no"), payload.get("timestamp_iso"), payload.get("entry"),
                        payload.get("initial_sl"), payload.get("tp1"), payload.get("tp2"), payload.get("tp3"),
                    )
                await self.broadcaster.broadcast(payload, [self._channel(key)])
                emitted += 1
        logger.info(
            "XM-TradeEdgePro cycle=%d instruments=%d ok=%d failed=%d new_signals=%d",
            self._cycle_number, len(keys), ok, failed, emitted,
        )

    async def _poll_instrument(self, instrument_key: str) -> list[dict[str, Any]]:
        if not is_market_open(_now_ist(), self.config):
            return []
        async with self._locks[instrument_key]:
            runtime = self._runtime.get(instrument_key)
            if runtime is None:
                return []
            today = _now_ist().date()
            if runtime.get("today_ist_date") != today.isoformat():
                intraday = await self._fetch_intraday(instrument_key)
                confirmed_today = self._confirmed_candles(intraday, _now_ist(), self.config)
                if not confirmed_today:
                    # Do not repeatedly refetch historical windows before the
                    # first completed candle of a new trading day is available.
                    return []
                meta = self._metadata(instrument_key)
                refreshed = await self._build_runtime(
                    instrument_key, meta, intraday=intraday
                )
                self._runtime[instrument_key] = refreshed
                self._persist_runtime(instrument_key, refreshed)
                # Existing sockets remain connected across midnight. Deliver
                # today's already-confirmed signals as live events after the
                # first completed candle establishes the new daily runtime.
                return [
                    {
                        "event": "signal",
                        "indicator": "xm_tradeedgepro",
                        **signal,
                    }
                    for signal in refreshed.get("signals", [])
                    if parse_ts(signal.get("timestamp_iso")) is not None
                    and parse_ts(signal.get("timestamp_iso")).date() == today
                ]

            intraday = await self._fetch_intraday(instrument_key)
            now = _now_ist()
            candles = self._confirmed_candles(
                self._merge_candles(runtime.get("history", []), intraday), now, self.config
            )
            if not candles:
                return []
            signals, state = calculate_tradeedge_signals(
                candles, instrument_key, runtime["meta"], today
            )
            known = {_signal_identity(item) for item in runtime.get("signals", [])}
            new_signals = [
                item for item in signals
                if _signal_identity(item) not in known
                and parse_ts(item.get("timestamp_iso")) is not None
                and parse_ts(item.get("timestamp_iso")).date() == today
            ]
            runtime.update({
                "candles": candles,
                "signals": signals,
                "state": state,
                "updated_at": now.isoformat(),
            })
            self._persist_runtime(instrument_key, runtime)
            return [
                {
                    "event": "signal",
                    "indicator": "xm_tradeedgepro",
                    **signal,
                }
                for signal in new_signals
            ]

    def websocket_readiness(self, instrument_key: str) -> dict[str, Any]:
        """Readiness is based on today's confirmed candles, not historical warm-up rows."""
        runtime = self._runtime.get(instrument_key) or {}
        today = _now_ist().date()
        has_today_candle = False
        for candle in runtime.get("candles") or []:
            timestamp = parse_ts(candle.get("timestamp"))
            if timestamp is None:
                continue
            local = timestamp.astimezone(IST) if timestamp.tzinfo else timestamp.replace(tzinfo=IST)
            if local.date() == today:
                has_today_candle = True
                break
        last_at = runtime.get("updated_at") if has_today_candle else None
        next_at = None
        if last_at:
            try:
                next_at = (datetime.fromisoformat(last_at) + timedelta(
                    seconds=max(5, self.config.xm_tradeedgepro_poll_seconds)
                )).isoformat()
            except ValueError:
                next_at = None
        return {
            "ready": has_today_candle,
            "last_calculation_at": last_at,
            "next_calculation_at": next_at,
            "cycle_number": self._cycle_number,
            "service_running": self._live_task is not None and not self._live_task.done(),
        }

    def snapshot(self, instrument_key: str) -> dict[str, Any] | None:
        runtime = self._runtime.get(instrument_key)
        if runtime is None:
            return None
        today = _now_ist().date().isoformat()
        if runtime.get("today_ist_date") != today:
            return None
        today_signals = [
            signal for signal in runtime.get("signals", [])
            if parse_ts(signal.get("timestamp_iso")) is not None
            and parse_ts(signal.get("timestamp_iso")).date().isoformat() == today
        ]
        return {
            "event": "snapshot",
            "indicator": "xm_tradeedgepro",
            "instrument": instrument_key,
            "contract": contract_type_for(runtime["meta"], instrument_key),
            "expiry": runtime["meta"].get("expiry"),
            "data_scope": "today_only",
            "today_ist_date": today,
            "signal_count": len(today_signals),
            "today_signal_count": len(today_signals),
            "signals": today_signals,
            "state": runtime.get("state", {}),
        }

    async def _calculate_batch_item(
        self, item: dict[str, str],
    ) -> dict[str, Any]:
        """Calculate one instrument directly from Upstox candles; never read/write cache."""
        if hasattr(self, "config") and not is_market_open(_now_ist(), self.config):
            raise XmTradeEdgeProError("XM-TradeEdgePro on-demand calculations are available only during the configured market session")
        key = item["instrument_key"]
        requested_symbol = item.get("trading_symbol") or None
        try:
            supplied_meta = item.get("metadata")
            if supplied_meta is not None:
                if not isinstance(supplied_meta, dict):
                    raise XmTradeEdgeProError(
                        f"Invalid supplied metadata for {key}: expected an object"
                    )
                meta = dict(supplied_meta)
                supplied_key = str(meta.get("instrument_key") or key)
                if supplied_key != key:
                    raise XmTradeEdgeProError(
                        f"Supplied metadata instrument_key mismatch for {key}"
                    )
                meta["instrument_key"] = key
            else:
                meta = self._metadata(key)
            if requested_symbol:
                meta = {**meta, "trading_symbol": requested_symbol}
            # Canonicalize case-only aliases for the Upstox request itself.
            source_key = str(meta.get("instrument_key") or key)
            runtime = await self._build_runtime(source_key, meta)
            signals = [
                {**signal, "instrument": key}
                for signal in (runtime.get("signals") or [])
            ]
            state = runtime.get("state") or {}
            today = _now_ist().date()
            today_signals = [
                signal for signal in signals
                if parse_ts(signal.get("timestamp_iso")) is not None
                and parse_ts(signal.get("timestamp_iso")).date() == today
            ]
            last_signal = max(
                signals,
                key=lambda signal: parse_ts(signal.get("timestamp_iso")) or datetime.min.replace(tzinfo=IST),
                default=None,
            )
            last_completed = state.get("last_ts")
            signal_ts = parse_ts(last_signal.get("timestamp_iso")) if last_signal else None
            completed_ts = parse_ts(last_completed)
            if last_signal is None:
                position = "NO_SIGNAL"
            elif signal_ts is not None and completed_ts is not None and signal_ts == completed_ts:
                position = "LATEST_SIGNAL"
            else:
                position = "LAST_SIGNAL"
            signal_date = signal_ts.date().isoformat() if signal_ts is not None else None
            if last_signal is None:
                message = "No signal found in available candle history"
            elif not today_signals:
                message = "No new signal today; showing the last available signal"
            else:
                message = None
            return {
                "instrument_key": key,
                "trading_symbol": requested_symbol or meta.get("trading_symbol"),
                "status": "success",
                "latest_signal": last_signal,
                "signal_position": position,
                "signal_count": len(signals),
                "today_signal_count": len(today_signals),
                "signal_date": signal_date,
                "last_completed_candle_at": last_completed,
                "updated_at": runtime.get("updated_at"),
                "message": message,
            }
        except XmTradeEdgeProError as exc:
            return {
                "instrument_key": key,
                "trading_symbol": requested_symbol,
                "status": "unavailable",
                "latest_signal": None,
                "signal_position": "UNAVAILABLE",
                "signal_count": 0,
                "today_signal_count": 0,
                "signal_date": None,
                "message": str(exc),
            }
        except Exception as exc:
            logger.exception("XM-TradeEdgePro batch calculation failed instrument=%s", key)
            return {
                "instrument_key": key,
                "trading_symbol": requested_symbol,
                "status": "error",
                "latest_signal": None,
                "signal_position": "ERROR",
                "signal_count": 0,
                "today_signal_count": 0,
                "signal_date": None,
                "message": str(exc)[:300] or type(exc).__name__,
            }

    async def latest_batch(self, instruments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Calculate today's signals on demand without using runtime or file cache."""
        return await asyncio.gather(
            *(self._calculate_batch_item(item) for item in instruments)
        )

    def status(self) -> dict[str, Any]:
        websocket_instruments = []
        for key in sorted(self._subscribed):
            runtime = self._runtime.get(key) or {}
            meta = runtime.get("meta") or {}
            websocket_instruments.append({
                "instrument_key": key,
                "trading_symbol": str(meta.get("trading_symbol") or ""),
            })
        return {
            "enabled": self.config.xm_tradeedgepro_enabled,
            "subscription_count": len(self._subscribed),
            "subscriptions": sorted(self._subscribed),
            "websocket_instruments": websocket_instruments,
            "subscriber_clients": dict(self._subscriber_refs),
            "cycle_number": self._cycle_number,
            "last_cycle_at": self._last_cycle_at.isoformat() if self._last_cycle_at else None,
            "poll_seconds": self.config.xm_tradeedgepro_poll_seconds,
            "warmup_days": self.config.xm_tradeedgepro_warmup_days,
            "channels": self.broadcaster.channel_counts(),
        }

    @staticmethod
    def _channel(instrument_key: str) -> str:
        return f"xm_tradeedgepro:{instrument_key}"

    async def shutdown(self) -> None:
        if self._live_task is not None and not self._live_task.done():
            self._live_task.cancel()
            try:
                await self._live_task
            except asyncio.CancelledError:
                pass
        self._live_task = None
