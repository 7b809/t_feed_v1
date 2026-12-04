"""Persist full-mode index and option-chain feeds as recoverable minute JSON.

The service consumes the existing MarketDataStreamerV3 connection. It never
creates a second Upstox WebSocket. Upstox I1 OHLC is stored verbatim; option
Greeks are independently aggregated as minute OHLC.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core import config
from core.live_feed_archive_config import (
    INDEX_ARCHIVE_CONFIG, OPTION_CHAIN_SELECTION_HOUR,
    OPTION_CHAIN_SELECTION_MINUTE, OPTION_CHAIN_RETRY_SECONDS,
    ARCHIVE_FLUSH_SECONDS, ARCHIVE_DATA_ROOT,
    MARKET_FEED_START_HOUR, MARKET_FEED_START_MINUTE,
    MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE,
)
from services.live_feed_service import live_feed_service
from services.option_contracts_service import option_contracts_service

logger = logging.getLogger(__name__)
_GREEKS = ("delta", "theta", "gamma", "vega", "rho")


def _tz():
    try:
        return ZoneInfo(config.MARKET_TIMEZONE)
    except Exception:
        return ZoneInfo("Asia/Kolkata")


def _now():
    return datetime.now(_tz())


def _safe(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    return str(value)


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_name(value):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(value)).strip("_")


class LiveFeedArchiveService:
    def __init__(self):
        self.root = config.PROJECT_ROOT / ARCHIVE_DATA_ROOT
        self._lock = threading.RLock()
        self._working = {}
        self._dirty = set()
        self._metadata = {}
        self._option_keys = set()
        self._selected_day = None
        self._last_selection_attempt = 0.0
        self._last_flush = 0.0
        self._stop = threading.Event()
        self._thread = None
        self._listeners_registered = False
        self._last_status = {"status": "starting"}
        self._window_state = None
        self._last_feed_start_attempt = 0.0
        self._last_session_finalize_attempt = 0.0
        self._market_day_cache = {}

    def start(self):
        if not self._listeners_registered:
            live_feed_service.add_feed_listener(self.on_feed)
            self._listeners_registered = True
        self._restore_working_state()
        if not self._thread or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="live-feed-archive", daemon=True
            )
            self._thread.start()
        # NIFTY index feed is mandatory and is already part of the core
        # subscription set. Other indices are static-config opt-ins.
        for slug, item in INDEX_ARCHIVE_CONFIG.items():
            if item.get("enabled") or item.get("mandatory"):
                live_feed_service.subscribe_instrument(item["instrument_key"])
        logger.info("[feed-archive] started; config=%s", self.configuration())
        return True

    def stop(self):
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=8)
        # Stop the shared socket before touching working archive state so
        # no listener callback can race the final flush/finalization.
        if live_feed_service.is_running():
            live_feed_service.stop()
        now = _now()
        if (
            self._is_market_day(now.date())
            and now.time() >= dt_time(
                MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE
            )
        ):
            self.finalize_session()
        self.flush(force=True)

    def configuration(self):
        return {
            slug: {**item, "enabled": bool(item.get("enabled") or item.get("mandatory"))}
            for slug, item in INDEX_ARCHIVE_CONFIG.items()
        }

    def _is_market_day(self, day: date) -> bool:
        if day.weekday() >= 5:
            return False
        key = day.isoformat()
        if key not in self._market_day_cache:
            allowed = True
            try:
                from services.market_holiday_service import market_holiday_service
                result = market_holiday_service.get_holiday(key)
                if result.get("status") == "error":
                    logger.warning(
                        "[feed-archive] holiday lookup failed for %s; "
                        "treating weekday as eligible: %s",
                        key, result.get("error"),
                    )
                else:
                    allowed = not bool(result.get("is_holiday"))
            except Exception:
                logger.exception(
                    "[feed-archive] holiday lookup unavailable for %s; "
                    "treating weekday as eligible", key,
                )
            self._market_day_cache[key] = allowed
            # Keep this cache small; the holiday service maintains its own TTL.
            if len(self._market_day_cache) > 20:
                self._market_day_cache = {key: allowed}
        return bool(self._market_day_cache[key])

    @staticmethod
    def _inside_market_window(now: datetime) -> bool:
        start = dt_time(MARKET_FEED_START_HOUR, MARKET_FEED_START_MINUTE)
        stop = dt_time(MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE)
        return start <= now.time() < stop

    def _next_market_start(self, now: datetime) -> datetime:
        candidate = now.date()
        if (not self._is_market_day(candidate)
                or now.time() >= dt_time(MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE)):
            candidate += timedelta(days=1)
        for _ in range(15):
            if self._is_market_day(candidate):
                return datetime.combine(
                    candidate,
                    dt_time(MARKET_FEED_START_HOUR, MARKET_FEED_START_MINUTE),
                    tzinfo=now.tzinfo,
                )
            candidate += timedelta(days=1)
        # Defensive fallback; normal exchange calendars always yield a weekday.
        return datetime.combine(
            candidate,
            dt_time(MARKET_FEED_START_HOUR, MARKET_FEED_START_MINUTE),
            tzinfo=now.tzinfo,
        )

    def _manage_market_window(self, now: datetime) -> bool:
        active = self._is_market_day(now.date()) and self._inside_market_window(now)
        if active:
            if self._window_state != "active":
                logger.info(
                    "[feed-archive] market window active; starting shared feed "
                    "(%02d:%02d-%02d:%02d %s)",
                    MARKET_FEED_START_HOUR, MARKET_FEED_START_MINUTE,
                    MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE,
                    getattr(config, "MARKET_TIMEZONE", "Asia/Kolkata"),
                )
            if (not live_feed_service.is_running()
                    and time.monotonic() - self._last_feed_start_attempt >= 10):
                self._last_feed_start_attempt = time.monotonic()
                live_feed_service.start()
            self._window_state = "active"
            return True

        was_active = self._window_state == "active"
        if live_feed_service.is_running():
            logger.info("[feed-archive] market window closed; stopping shared feed")
            live_feed_service.stop()
        stop_time = dt_time(MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE)
        has_today_working_state = any(
            state.get("session_date") == now.date().isoformat()
            for state in self._working.values()
        )
        retry_due = (
            now.time() >= stop_time
            and has_today_working_state
            and time.monotonic() - self._last_session_finalize_attempt >= 10
        )
        if was_active or retry_due:
            self._last_session_finalize_attempt = time.monotonic()
            self.finalize_session()
        if self._window_state != "idle":
            next_start = self._next_market_start(now)
            logger.info(
                "[feed-archive] idle mode — no market-data WebSocket or "
                "collection until next market day %s",
                next_start.strftime("%A %Y-%m-%d %H:%M %Z"),
            )
        self._window_state = "idle"
        return False

    def _run(self):
        while not self._stop.wait(1):
            now = _now()
            market_active = self._manage_market_window(now)
            if market_active and (
                now.hour > OPTION_CHAIN_SELECTION_HOUR
                or (now.hour == OPTION_CHAIN_SELECTION_HOUR
                    and now.minute >= OPTION_CHAIN_SELECTION_MINUTE)
            ):
                self.select_due_option_chains()
            if time.monotonic() - self._last_flush >= ARCHIVE_FLUSH_SECONDS:
                self.flush()

    def select_due_option_chains(self, force=False):
        now = _now()
        today = now.date().isoformat()
        if not (self._is_market_day(now.date()) and self._inside_market_window(now)):
            self._last_status = {
                "status": "idle", "date": today,
                "reason": "outside_market_window",
            }
            return self._last_status
        with self._lock:
            if self._selected_day == today and not force:
                return self._last_status
            if (not force and time.monotonic() - self._last_selection_attempt
                    < OPTION_CHAIN_RETRY_SECONDS):
                return self._last_status
            self._last_selection_attempt = time.monotonic()

        # Only NIFTY is mandatory today. Other index maps are prepared for
        # future enablement without adding env-driven configuration.
        targets = [
            (slug, item) for slug, item in INDEX_ARCHIVE_CONFIG.items()
            if item.get("mandatory") or (
                item.get("enabled") and item.get("option_chain_enabled", True)
            )
        ]
        results = []
        for slug, item in targets:
            try:
                result = self._select_one(slug, item, today)
                results.append(result)
            except Exception as exc:
                logger.exception("[feed-archive] option selection failed: %s", slug)
                results.append({"underlying": slug, "status": "error",
                                "error": f"{type(exc).__name__}: {exc}"})
        status = "ok" if results and all(x["status"] == "ok" for x in results) else "partial"
        with self._lock:
            self._selected_day = today if status == "ok" else None
            self._last_status = {"status": status, "date": today, "results": results}
        return self._last_status

    def _select_one(self, slug, item, day):
        key = item["instrument_key"]
        ltp = live_feed_service.get_latest_ltp(key)
        if ltp is None:
            raise RuntimeError(f"No live LTP available for {key}; retry scheduled")
        radius = float(item["strike_range_points"])
        expiries = option_contracts_service.list_expiries(
            underlying_key=key, force_refresh=True
        ).get("expiries") or []
        today = date.fromisoformat(day)
        valid = []
        for value in expiries:
            try:
                expiry = date.fromisoformat(str(value)[:10])
                if expiry >= today:
                    valid.append(expiry)
            except ValueError:
                continue
        if not valid:
            raise RuntimeError(f"No valid expiry returned for {key}")
        # Expiry today remains valid for today's session; only dates before
        # today are discarded.
        expiry = min(valid).isoformat()
        lower, upper = ltp - radius, ltp + radius
        fetched = option_contracts_service.fetch(
            underlying_key=key, strike_min=lower, strike_max=upper,
            expiry_date=expiry, instrument_type=None, force_refresh=True,
        )
        contracts = fetched.get("contracts") or []
        if not contracts:
            raise RuntimeError(f"No contracts returned for {key}, expiry={expiry}")
        folder = self.root / "option_chain" / slug / day
        folder.mkdir(parents=True, exist_ok=True)
        manifest = {
            "date": day, "underlying": slug, "underlying_key": key,
            "underlying_ltp_at_selection": ltp,
            "strike_min": lower, "strike_max": upper, "expiry_date": expiry,
            "selected_at": _now().isoformat(), "count": len(contracts),
            "contracts": [_safe(c) for c in contracts],
        }
        self._atomic_json(folder / "instruments.json", manifest)
        subscribed, failed = [], []
        for contract in contracts:
            instrument_key = str(contract.get("instrument_key") or "").strip()
            if not instrument_key:
                failed.append({"contract": _safe(contract), "reason": "missing instrument_key"})
                continue
            try:
                from services.instrument_registry import instrument_registry
                # register_adhoc is idempotent and backfills missing fields
                # on existing entries, so always pass the full contract
                # metadata rather than only registering unseen keys.
                instrument_registry.register_adhoc(
                    instrument_key,
                    trading_symbol=contract.get("trading_symbol") or instrument_key,
                    underlying=slug,
                    strike_price=contract.get("strike_price"),
                    strike_type=contract.get("instrument_type"),
                    expiry=contract.get("expiry"),
                    lot_size=contract.get("lot_size"),
                    exchange=contract.get("exchange"),
                    segment=contract.get("segment"),
                )
                if live_feed_service.subscribe_instrument(instrument_key):
                    subscribed.append(instrument_key)
                    self._option_keys.add(instrument_key)
                    self._metadata[instrument_key] = {
                        "kind": "option", "slug": slug, "date": day,
                        "contract": _safe(contract),
                    }
                else:
                    failed.append({"instrument_key": instrument_key, "reason": "subscribe_failed"})
            except Exception as exc:
                failed.append({"instrument_key": instrument_key, "reason": str(exc)})
        self._last_status = {
            "status": "ok" if not failed else "partial",
            "underlying": slug, "expiry_date": expiry,
            "selected": len(contracts), "subscribed": len(subscribed),
            "failed": failed,
        }
        logger.info("[feed-archive] selected %s contracts=%d subscribed=%d failed=%d expiry=%s",
                    slug, len(contracts), len(subscribed), len(failed), expiry)
        return self._last_status

    def on_feed(self, instrument_key: str, feed: dict, current_ts=None):
        now = _now()
        if not isinstance(feed, dict) or not (self._is_market_day(now.date()) and self._inside_market_window(now)):
            return
        index_cfg = next((
            (slug, item) for slug, item in INDEX_ARCHIVE_CONFIG.items()
            if (item.get("enabled") or item.get("mandatory"))
            and item["instrument_key"] == instrument_key
        ), None)
        option_meta = self._metadata.get(instrument_key)
        if not index_cfg and not option_meta:
            return
        body = self._feed_body(feed, "index" if index_cfg else "option", current_ts)
        if not body:
            return
        if index_cfg:
            slug, item = index_cfg
            path = self.root / "index" / slug
            meta = {"kind": "index", "slug": slug, "instrument_key": instrument_key,
                    "trading_symbol": item["label"]}
        else:
            slug = option_meta["slug"]
            path = self.root / "option_chain" / slug / option_meta["date"] / "live_feed"
            meta = option_meta
        path.mkdir(parents=True, exist_ok=True)
        file_path = path / f"{_safe_name(instrument_key)}.json"
        with self._lock:
            state = self._working.get(instrument_key)
            minute = body.get("i1")
            minute_ts = str(minute.get("ts")) if isinstance(minute, dict) else None
            if minute_ts:
                if state and state.get("minute_ts") != minute_ts:
                    # Never discard the previous minute when its disk write
                    # fails. Keep it as the working state and retry on the
                    # next feed update for this instrument.
                    if not self._finalize(instrument_key, state):
                        logger.error(
                            "[feed-archive] retaining unfinalized minute "
                            "instrument=%s minute_ts=%s",
                            instrument_key, state.get("minute_ts"),
                        )
                        return
                    state = None
                if state is None:
                    state = self._new_minute(minute_ts, minute, body)
                else:
                    # Upstox owns the I1 OHLC. Keep its latest update for
                    # this same minute; never synthesize OHLC from LTP.
                    state["upstox_ohlc"] = _safe(minute)
                    state["snapshot"] = body
                    self._update_greeks(state, body.get("greeks") or {})
                    state["updated_at"] = _now().isoformat()
                self._working[instrument_key] = state
            elif state is not None:
                # Some full-feed updates may carry LTPC/depth/Greeks without
                # an I1 row. Refresh the snapshot, but do not create a candle
                # or change its Upstox minute OHLC.
                state["snapshot"] = body
                self._update_greeks(state, body.get("greeks") or {})
                state["updated_at"] = _now().isoformat()
                self._working[instrument_key] = state
            record = self._metadata.setdefault(instrument_key, {})
            record.update(meta)
            record["file_path"] = str(file_path.relative_to(config.PROJECT_ROOT))
            self._dirty.add(instrument_key)
            self._write_instrument_manifest(path, record)

    def _feed_body(self, feed, kind, current_ts=None):
        ff = feed.get("fullFeed") or feed.get("ff") or {}
        market = feed.get("marketFF") or ff.get("marketFF") or {}
        index = feed.get("indexFF") or ff.get("indexFF") or {}
        # V3 index payloads can place indexFF beneath fullFeed; legacy
        # ff.indexFF is tolerated as a payload shape, not as an endpoint.
        source = index if index else market
        if not source:
            source = ff if isinstance(ff, dict) else {}
        ohlc = (source.get("marketOHLC") or ff.get("marketOHLC")
                or feed.get("marketOHLC") or {})
        rows = ohlc.get("ohlc") if isinstance(ohlc, dict) else []
        i1 = next((x for x in reversed(rows or [])
                   if isinstance(x, dict) and str(x.get("interval")).upper() == "I1"), None)
        ltpc = (
            feed.get("ltpc") or ff.get("ltpc") or source.get("ltpc")
            or market.get("ltpc") or index.get("ltpc") or {}
        )
        market_level = (
            feed.get("marketLevel") or ff.get("marketLevel")
            or market.get("marketLevel") or index.get("marketLevel") or {}
        )
        extended_feed = (
            feed.get("eFeedDetails") or ff.get("eFeedDetails")
            or market.get("eFeedDetails") or index.get("eFeedDetails") or {}
        )
        greeks = market.get("optionGreeks") or feed.get("optionGreeks") or {}
        # Retain snapshot-only updates too. A candle is created/advanced
        # exclusively when Upstox supplies an I1 row with its own timestamp.
        if not i1 and not any((ltpc, market_level, extended_feed, market, index)):
            return None
        return {
            "i1": _safe(i1), "ltpc": _safe(ltpc),
            "greeks": _safe(greeks),
            "market_depth": _safe(market_level),
            "extended_feed": _safe(extended_feed),
            "market_snapshot": _safe(market),
            "index_snapshot": _safe(index),
            "one_day_ohlc": _safe(next((x for x in rows or []
                if isinstance(x, dict) and str(x.get("interval")).lower() in ("1d", "d")), None)),
            "i30_ohlc": _safe([x for x in rows or [] if isinstance(x, dict)
                and str(x.get("interval")).upper() == "I30"]),
            "current_ts": current_ts,
            "received_at": _now().isoformat(),
        }

    def _new_minute(self, ts, candle, body):
        state = {
            "minute_ts": ts, "session_date": _now().date().isoformat(), "upstox_ohlc": _safe(candle),
            "snapshot": body, "greeks_ohlc": {},
            "started_at": _now().isoformat(), "updated_at": _now().isoformat(),
        }
        self._update_greeks(state, body.get("greeks") or {})
        return state

    def _update_greeks(self, state, greeks):
        for name in _GREEKS:
            value = _number(greeks.get(name))
            if value is None:
                continue
            bar = state["greeks_ohlc"].get(name)
            if bar is None:
                state["greeks_ohlc"][name] = {
                    "open": value, "high": value, "low": value, "close": value
                }
            else:
                bar["high"] = max(bar["high"], value)
                bar["low"] = min(bar["low"], value)
                bar["close"] = value

    def _finalize(self, key, state):
        meta = self._metadata.get(key) or {}
        relative_path = meta.get("file_path")
        if not relative_path:
            logger.error(
                "[feed-archive] cannot finalize %s: instrument file path is missing",
                key,
            )
            return False
        file_path = config.PROJECT_ROOT / relative_path
        try:
            existing = (
                json.loads(file_path.read_text(encoding="utf-8"))
                if file_path.exists() else {}
            )
            candles = existing.setdefault("candles", [])
            if not isinstance(candles, list):
                raise ValueError(f"Invalid candles collection in {file_path}")
            if not any(
                str(item.get("minute_ts")) == str(state["minute_ts"])
                for item in candles if isinstance(item, dict)
            ):
                candles.append({
                    "minute_ts": state["minute_ts"],
                    "upstox_ohlc": state["upstox_ohlc"],
                    "greeks_ohlc": state["greeks_ohlc"],
                    "snapshot": state["snapshot"],
                    "finalized_at": _now().isoformat(),
                })
                candles.sort(key=lambda item: str(item.get("minute_ts")))
            existing.update({"instrument": meta, "updated_at": _now().isoformat()})
            self._atomic_json(file_path, existing)
            return True
        except Exception:
            logger.exception("[feed-archive] minute finalize failed for %s", key)
            return False

    def finalize_session(self):
        """Finalize the last observed I1 candle after the market window closes."""
        with self._lock:
            finalized = 0
            retained = 0
            for key, state in list(self._working.items()):
                if not self._finalize(key, state):
                    retained += 1
                    self._dirty.add(key)
                    continue
                self._working.pop(key, None)
                self._dirty.discard(key)
                meta = self._metadata.get(key) or {}
                relative_path = meta.get("file_path")
                if relative_path:
                    sidecar = (config.PROJECT_ROOT / relative_path).with_suffix(
                        ".state.json"
                    )
                    try:
                        sidecar.unlink(missing_ok=True)
                    except OSError:
                        logger.exception(
                            "[feed-archive] could not remove finalized state file %s",
                            sidecar,
                        )
                finalized += 1
            logger.info(
                "[feed-archive] session close finalization complete "
                "finalized=%d retained_for_retry=%d",
                finalized, retained,
            )
        if retained:
            self.flush(force=True)

    def flush(self, force=False):
        with self._lock:
            keys = list(self._dirty)
            for key in keys:
                meta = self._metadata.get(key) or {}
                if not meta.get("file_path"):
                    continue
                file_path = config.PROJECT_ROOT / meta["file_path"]
                file_path.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "instrument": meta,
                    "working_minute": _safe(self._working.get(key)),
                    "updated_at": _now().isoformat(),
                }
                try:
                    self._atomic_json(file_path.with_suffix(".state.json"), payload)
                    self._dirty.discard(key)
                except Exception:
                    logger.exception("[feed-archive] state flush failed for %s", key)
            self._last_flush = time.monotonic()

    def _restore_working_state(self):
        # Restore today's working state. If the process missed its
        # market-close callback, finalize an older session's last I1 minute
        # idempotently before leaving that session's archive untouched.
        state_files = list(self.root.glob("option_chain/*/*/live_feed/*.state.json"))
        state_files += list(self.root.glob("index/*/*.state.json"))
        for file_path in state_files:
            try:
                payload = json.loads(file_path.read_text(encoding="utf-8"))
                meta = payload.get("instrument") or {}
                state = payload.get("working_minute")
                if not state:
                    continue
                contract = meta.get("contract") or {}
                key = str(meta.get("instrument_key") or contract.get("instrument_key") or "")
                if not key:
                    continue

                session_date = str(state.get("session_date") or "")
                today = _now().date().isoformat()
                self._metadata[key] = meta
                if session_date == today:
                    self._working[key] = state
                    if meta.get("kind") == "option":
                        self._option_keys.add(key)
                    live_feed_service.subscribe_instrument(key)
                elif session_date and session_date < today:
                    # Recover a prior session's last working minute after a
                    # process crash/restart. It is now closed, and finalize
                    # is idempotent if the candle was already written.
                    if self._finalize(key, state):
                        try:
                            file_path.unlink(missing_ok=True)
                        except OSError:
                            logger.exception(
                                "[feed-archive] recovered minute but could not "
                                "remove old state file %s", file_path,
                            )
                        logger.info(
                            "[feed-archive] recovered previous session minute "
                            "instrument=%s session_date=%s",
                            key, session_date,
                        )
                    else:
                        logger.error(
                            "[feed-archive] previous session state retained "
                            "because finalization failed: %s", file_path,
                        )
            except Exception:
                logger.exception("[feed-archive] state restore failed: %s", file_path)

    def _write_instrument_manifest(self, folder, meta):
        if folder.name == "live_feed":
            folder = folder.parent
        manifest = folder / "instruments.json"
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
        except Exception:
            payload = {}
        entries = payload.setdefault("instruments", [])
        key = meta.get("instrument_key") or (meta.get("contract") or {}).get("instrument_key")
        if any((item.get("instrument_key") or (item.get("contract") or {}).get("instrument_key")) == key for item in entries):
            return
        entries.append(_safe(meta))
        payload["updated_at"] = _now().isoformat()
        self._atomic_json(manifest, payload)

    @staticmethod
    def _atomic_json(path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(_safe(payload), ensure_ascii=False, indent=2,
                                   allow_nan=False), encoding="utf-8")
        temp.replace(path)


live_feed_archive_service = LiveFeedArchiveService()
