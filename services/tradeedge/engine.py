"""XM-TradeEdgePro: isolated NIFTY 50 1m signal engine."""
from __future__ import annotations

import html
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone, time as clock_time
from zoneinfo import ZoneInfo

from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError

from core import config
from core.logger import get_logger
from services.tradeedge.indicator_calculator import calculate_series
from services.tradeedge.strategy import TradeLifecycle, detect_signal, parse_time

logger = get_logger(__file__)


class TradeEdgeRepository:
    def __init__(self, instrument_key=None):
        self.client = None
        self.lock = threading.Lock()
        self.owner = str(uuid.uuid4())
        key = instrument_key or getattr(config, "TRADEEDGE_INSTRUMENT_KEY", "NSE_INDEX|Nifty 50")
        self.lock_id = f"{key}:1m"

    def db(self):
        if self.client is None:
            with self.lock:
                if self.client is None:
                    if not config.MONGO_URI:
                        raise RuntimeError("MONGO_URL/MONGO_URI is not configured")
                    self.client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=4000,
                                              connectTimeoutMS=4000, socketTimeoutMS=8000,
                                              retryWrites=True, appname="NG7-XM-TradeEdgePro")
        return self.client[config.MONGO_DB]

    def collections(self):
        db = self.db()
        return {name: db[f"tradeedge_{name}"] for name in
                ("candles", "signals", "active_state", "events", "alert_outbox", "locks", "option_selection")}

    def indexes(self):
        c = self.collections()
        c["candles"].create_index([("instrument_key", 1), ("timeframe", 1), ("timestamp", 1)], unique=True)
        for name in ("signals", "events", "alert_outbox"):
            c[name].create_index("event_key", unique=True)
        c["alert_outbox"].create_index([("status", 1), ("next_attempt_at", 1)])

    def acquire(self):
        now = datetime.now(timezone.utc)
        try:
            doc = self.collections()["locks"].find_one_and_update(
                {"_id": self.lock_id, "$or": [{"lease_until": {"$lte": now}}, {"owner": self.owner}]},
                {"$set": {"owner": self.owner, "lease_until": now + timedelta(seconds=45)}},
                upsert=True, return_document=ReturnDocument.AFTER)
            return bool(doc and doc.get("owner") == self.owner)
        except DuplicateKeyError:
            return False

    def renew(self):
        now = datetime.now(timezone.utc)
        result = self.collections()["locks"].update_one(
            {"_id": self.lock_id, "owner": self.owner},
            {"$set": {"lease_until": now + timedelta(seconds=45)}})
        return result.matched_count == 1

    def release(self):
        try:
            self.collections()["locks"].delete_one({"_id": self.lock_id, "owner": self.owner})
        except Exception:
            logger.exception("[tradeedge] lease release failed")

    def save_bar(self, instrument, bar):
        self.collections()["candles"].update_one(
            {"instrument_key": instrument, "timeframe": "1m", "timestamp": bar["timestamp"]},
            {"$set": {**bar, "instrument_key": instrument, "timeframe": "1m",
                      "updated_at": datetime.now(timezone.utc)}}, upsert=True)

    def save_state(self, state, indicators):
        self.collections()["active_state"].replace_one(
            {"_id": self.lock_id}, {"_id": self.lock_id, "state": state,
             "indicators": indicators, "updated_at": datetime.now(timezone.utc)}, upsert=True)

    @staticmethod
    def event_key(instrument, event):
        return f"{instrument}|1m|{event.get('timestamp')}|{event.get('trade_id')}|{event.get('event_type')}"

    def record_event(self, instrument, event):
        key = self.event_key(instrument, event)
        now = datetime.now(timezone.utc)
        doc = {**event, "event_key": key, "instrument_key": instrument, "timeframe": "1m",
               "strategy_tag": getattr(config, "TRADEEDGE_STRATEGY_TAG", "XM_TRADEEDGE_PRO"),
               "status": "pending", "attempts": 0, "next_attempt_at": now, "created_at": now}
        try:
            self.collections()["alert_outbox"].insert_one(dict(doc))
        except DuplicateKeyError:
            return False
        try:
            self.collections()["events"].update_one({"event_key": key}, {"$setOnInsert": doc}, upsert=True)
            if event.get("event_type") == "ENTRY":
                self.collections()["signals"].update_one({"event_key": key}, {"$setOnInsert": doc}, upsert=True)
        except Exception:
            logger.exception("[tradeedge] event persistence incomplete; outbox retained key=%s", key)
        return True

    def mark_alert(self, key, success, error=None):
        now = datetime.now(timezone.utc)
        if success:
            update = {"$set": {"status": "sent", "sent_at": now, "last_error": None}}
        else:
            doc = self.collections()["alert_outbox"].find_one({"event_key": key}, {"attempts": 1}) or {}
            attempts = int(doc.get("attempts", 0)) + 1
            status = "pending" if getattr(config, "TRADEEDGE_ALERT_RETRY_ENABLED", True) else "failed"
            update = {"$set": {"status": status, "attempts": attempts, "last_error": error,
                               "next_attempt_at": now + timedelta(seconds=min(300, 2 ** min(attempts, 8)))}}
        self.collections()["alert_outbox"].update_one({"event_key": key}, update)

    def signals(self, limit, instrument_keys=None):
        query = {"instrument_key": {"$in": list(instrument_keys)}} if instrument_keys else {}
        return list(self.collections()["signals"].find(query, {"_id": 0}).sort("created_at", -1).limit(limit))

    def pending(self, instrument_key=None):
        query = {"status": "pending", "next_attempt_at": {"$lte": datetime.now(timezone.utc)}}
        if instrument_key:
            query["instrument_key"] = instrument_key
        return list(self.collections()["alert_outbox"].find(query).sort("created_at", 1).limit(20))

    def get_option_selection(self, trading_day):
        return self.collections()["option_selection"].find_one({"_id": str(trading_day)}, {"_id": 0})

    def save_option_selection(self, trading_day, selection):
        self.collections()["option_selection"].update_one(
            {"_id": str(trading_day)},
            {"$set": {**selection, "trading_day": str(trading_day), "updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )

    def close(self):
        if self.client:
            self.client.close()
            self.client = None


def _format_alert(event):
    def ist(value):
        dt = parse_time(value)
        return dt.strftime("%d-%b-%Y %I:%M:%S %p IST") if dt else str(value or "—")
    kind = str(event.get("event_type", "EVENT"))
    title = str(event.get("signal") or kind).replace("_", " ")
    price = float(event.get("price", event.get("entry_price", 0)) or 0)
    rows = [
        f"• <b>Instrument:</b> {html.escape(str(event.get('trading_symbol') or event.get('instrument_key') or 'NIFTY 50'))}",
        f"• <b>Contract:</b> {html.escape(str(event.get('strike') or 'INDEX'))} {html.escape(str(event.get('type') or ''))} · Expiry {html.escape(str(event.get('expiry') or '—'))}",
        f"• <b>Signal:</b> {html.escape(title)}",
        f"• <b>Trade ID:</b> <code>{html.escape(str(event.get('trade_id') or '—'))}</code>",
        f"• <b>Signal #:</b> {event.get('signal_seq', '—')}",
        f"• <b>Time:</b> {html.escape(ist(event.get('timestamp')))}",
        f"• <b>Price:</b> <code>{price:,.2f}</code>",
    ]
    if kind == "ENTRY":
        for label, key in (("Entry", "entry_price"), ("Initial SL", "initial_sl"),
                           ("TP1", "tp1"), ("TP2", "tp2"), ("TP3", "tp3")):
            if event.get(key) is not None:
                rows.append(f"• <b>{label}:</b> <code>{float(event[key]):,.2f}</code>")
        for label, key in (("RSI", "rsi"), ("EMA150", "ema150"), ("EMA250", "ema250"),
                           ("HMA55", "hma55"), ("MACD histogram", "macd_hist"), ("ADX", "adx")):
            rows.append(f"• <b>{label}:</b> {event.get(key) if event.get(key) is not None else '—'}")
        rows.append(f"• <b>Trend:</b> {html.escape(str(event.get('trend_state') or '—'))}")
    return "<b>XM-TRADEEDGE PRO</b>\n" + "\n".join(rows) + "\n\n<i>1m · Confirmed candle close · Signal only</i>"


class TradeEdgeEngine:
    def __init__(self, instrument_key=None, instrument_meta=None):
        self.instrument = instrument_key or getattr(config, "TRADEEDGE_INSTRUMENT_KEY", "NSE_INDEX|Nifty 50")
        self.instrument_meta = dict(instrument_meta or {})
        raw_tag = str(self.instrument_meta.get("trading_symbol") or self.instrument.split("|")[-1])
        self.instrument_tag = "".join(ch if ch.isalnum() else "_" for ch in raw_tag).strip("_")[:48] or "TRADEEDGE"
        self.repo = TradeEdgeRepository(self.instrument)
        self.bars = deque(maxlen=10000)
        self.lifecycle = TradeLifecycle(instrument_tag=self.instrument_tag)
        self.latest = {}
        self.ready = False
        self.status_value = "stopped"
        self.last_error = None
        self.last_timestamp = None
        self.started_at = None
        self.lease_acquired = False
        self.stop_event = threading.Event()
        self.worker = None
        self.lock = threading.RLock()
        self.last_renewal = 0.0
        self.last_poll_at = None
        self.poll_interval_seconds = max(
            5, int(getattr(config, "TRADEEDGE_POLL_INTERVAL_SECONDS", 10))
        )
        self.day_cache = {}

    def status(self):
        return {"enabled": bool(getattr(config, "TRADEEDGE_ENABLED", False)),
                "status": self.status_value, "ready": self.ready,
                "started_at": getattr(self, "started_at", None),
                "instrument_key": self.instrument, "trading_symbol": self.instrument_meta.get("trading_symbol"),
                "role": "INDEX" if self.instrument == getattr(config, "TRADEEDGE_INSTRUMENT_KEY", "NSE_INDEX|Nifty 50") else "OPTION",
                "timeframe": "1m",
                "signal_mode": "completed_rest_candle", "data_mode": "upstox_v3_intraday_poll",
                "poll_interval_seconds": self.poll_interval_seconds,
                "last_poll_at": self.last_poll_at, "recovery_mode": "rebuild",
                "bars_loaded": len(self.bars), "last_candle": self.last_timestamp,
                "last_error": self.last_error}

    def filters(self):
        return {
            "strong_signals_only": getattr(config, "TRADEEDGE_STRONG_SIGNALS_ONLY", False),
            "consolidation_filter": getattr(config, "TRADEEDGE_CONSOLIDATION_FILTER", False),
            "high_volume_filter": getattr(config, "TRADEEDGE_HIGH_VOLUME_FILTER", False),
            "trend_cloud_filter": getattr(config, "TRADEEDGE_TREND_CLOUD_FILTER", False),
            "trend_cloud_period": getattr(config, "TRADEEDGE_TREND_CLOUD_PERIOD", "New"),
        }

    def trading_day(self, day):
        """Require the NSE index and NFO derivatives venues to be open.

        Upstox returns exchange-specific closures. A holiday affecting an
        unrelated venue (for example MCX only) must not suppress this engine.
        Unknown/error calendar responses fail closed.
        """
        key = day.isoformat()
        if key not in self.day_cache:
            try:
                day_names = {
                    "mon": 0, "tue": 1, "wed": 2, "thu": 3,
                    "fri": 4, "sat": 5, "sun": 6,
                }
                configured = getattr(config, "MARKET_SESSION_DAYS", "mon,tue,wed,thu,fri")
                allowed = {
                    day_names[item.strip()[:3].lower()]
                    for item in str(configured).split(",")
                    if item.strip()[:3].lower() in day_names
                } or {0, 1, 2, 3, 4}
                if day.weekday() not in allowed:
                    self.day_cache[key] = False
                else:
                    from services.market_holiday_service import market_holiday_service
                    payload = market_holiday_service.get_holiday(key)
                    if payload.get("status") == "error":
                        logger.error(
                            "[tradeedge] exchange calendar unavailable date=%s; keeping engine closed",
                            key,
                        )
                        self.day_cache[key] = False
                    else:
                        relevant_closure = False
                        unknown_closure = False
                        for item in payload.get("holidays") or []:
                            if not isinstance(item, dict):
                                unknown_closure = True
                                break
                            closed = {
                                str(exchange).strip().upper()
                                for exchange in (item.get("closed_exchanges") or [])
                            }
                            if not closed:
                                unknown_closure = True
                                break
                            if closed.intersection({"NSE", "NFO"}):
                                relevant_closure = True
                                break
                        self.day_cache[key] = not relevant_closure and not unknown_closure
                        if relevant_closure or unknown_closure:
                            logger.info(
                                "[tradeedge] NSE/NFO trading holiday date=%s; engine remains inactive",
                                key,
                            )
            except Exception:
                logger.exception("[tradeedge] exchange calendar failed date=%s", key)
                self.day_cache[key] = False
        return self.day_cache[key]

    def in_session(self, dt):
        """Return True only inside the configured, exchange-open session.

        Check the wall-clock window first so off-hours checks never call the
        exchange holiday API. Holiday lookup is therefore needed only during
        the configured trading window, and failures remain fail-closed.
        """
        try:
            sh, sm = map(int, getattr(config, "TRADEEDGE_MARKET_START", "09:15").split(":"))
            eh, em = map(int, getattr(config, "TRADEEDGE_MARKET_END", "15:30").split(":"))
            current = dt.time().replace(tzinfo=None)
            if not (clock_time(sh, sm) <= current < clock_time(eh, em)):
                return False
            return self.trading_day(dt.date())
        except Exception:
            logger.exception("[tradeedge] invalid strategy session configuration")
            return False

    def load_history(self):
        from services.tradeedge.market_data import fetch_tradeedge_candles

        days = max(1, min(30, int(getattr(config, "TRADEEDGE_HISTORICAL_LOOKBACK_DAYS", 30))))
        source = fetch_tradeedge_candles(self.instrument, lookback_days=days)
        now = datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata")))
        cutoff = now.replace(second=0, microsecond=0)
        bars, seen = [], set()

        for raw in source:
            dt = parse_time(raw.get("timestamp") or raw.get("time"))
            if dt is None:
                continue
            dt = dt.replace(second=0, microsecond=0)
            if dt >= cutoff or not self.in_session(dt) or dt.isoformat() in seen:
                continue
            try:
                bar = {
                    "timestamp": dt.isoformat(),
                    "open": float(raw["open"]),
                    "high": float(raw["high"]),
                    "low": float(raw["low"]),
                    "close": float(raw["close"]),
                    "volume": float(raw.get("volume") or 0),
                }
            except (KeyError, TypeError, ValueError):
                logger.warning(
                    "[tradeedge] invalid historical candle skipped instrument=%s timestamp=%s",
                    self.instrument, raw.get("timestamp"),
                )
                continue
            seen.add(dt.isoformat())
            bars.append(bar)

        bars.sort(key=lambda item: item["timestamp"])
        limit = int(getattr(config, "TRADEEDGE_HISTORICAL_LOOKBACK", 2000))
        logger.info(
            "[tradeedge] standalone history loaded instrument=%s candles=%d "
            "minimum=%d lookback_days=%d last=%s",
            self.instrument, min(len(bars), limit),
            int(getattr(config, "TRADEEDGE_MIN_WARMUP_BARS", 500)),
            days, bars[-1]["timestamp"] if bars else None,
        )
        return bars[-limit:]

    def rebuild_history(self):
        bars = self.load_history()
        minimum = int(getattr(config, "TRADEEDGE_MIN_WARMUP_BARS", 500))
        if len(bars) < minimum:
            raise RuntimeError(f"Insufficient completed history: {len(bars)} bars; minimum={minimum}")
        factor = 7.0 if getattr(config, "TRADEEDGE_TREND_CLOUD_PERIOD", "New") == "Long term" else 4.0
        enriched = calculate_series(bars, trend_cloud_factor=factor)
        lifecycle = TradeLifecycle(instrument_tag=self.instrument_tag)
        previous = None
        for bar in enriched:
            if previous is not None:
                lifecycle.on_bar(bar, detect_signal(bar, previous, self.filters()))
            previous = bar
        self.bars = deque(enriched, maxlen=10000)
        self.lifecycle = lifecycle
        self.latest = enriched[-1]
        self.last_timestamp = enriched[-1]["timestamp"]
        self.repo.save_state(lifecycle.snapshot(), self.latest)
        return len(enriched)

    def start(self):
        if not getattr(config, "TRADEEDGE_ENABLED", False):
            self.status_value = "disabled"
            return False
        now = datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata")))
        if not self.in_session(now):
            self.status_value = "outside_market_hours"
            logger.info(
                "[tradeedge] start skipped outside market session instrument=%s time=%s",
                self.instrument, now.isoformat(),
            )
            return False
        with self.lock:
            if self.worker and self.worker.is_alive():
                return self.ready
            self.status_value = "starting"
            try:
                if not getattr(config, "TRADEEDGE_STATE_PERSISTENCE_ENABLED", True):
                    raise RuntimeError("TradeEdge requires state persistence")
                self.repo.indexes()
                if not self.repo.acquire():
                    self.status_value = "standby"
                    logger.warning("[tradeedge] another worker owns the strategy lease instrument=%s", self.instrument)
                    self.repo.close()
                    return False
                self.lease_acquired = True
                count = self.rebuild_history()
                self.stop_event.clear()
                self.ready = True
                self.status_value = "running"
                self.worker = threading.Thread(
                    target=self.run, name="xm-tradeedge-candle-poller", daemon=True
                )
                self.worker.start()
                self.started_at = datetime.now(ZoneInfo("Asia/Kolkata")).isoformat()
                logger.info("[tradeedge] started instrument=%s candles=%d last=%s",
                            self.instrument, count, self.last_timestamp)
                self.notify("XM-TradeEdgePro Started",
                            f"Instrument: {self.instrument_meta.get('trading_symbol') or self.instrument}\nTimeframe: 1m\nSignal: confirmed close\nRecovery: rebuild\nCandles rebuilt: {count}")
                return True
            except Exception as exc:
                self.ready = False
                self.status_value = "error"
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("[tradeedge] startup failed; signal engine remains disabled")
                self.notify("XM-TradeEdgePro Startup Failed", self.last_error, "ERROR")
                if self.lease_acquired:
                    self.repo.release()
                    self.lease_acquired = False
                self.repo.close()
                return False

    def poll_completed_candles(self):
        """Fetch today's 1m candles and process only fully closed intervals."""
        from services.tradeedge.market_data import fetch_tradeedge_intraday_candles

        now = datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata")))
        if not self.in_session(now):
            return 0
        candles = fetch_tradeedge_intraday_candles(self.instrument)
        self.last_poll_at = now.isoformat()
        completed = 0

        for bar in candles:
            dt = parse_time(bar.get("timestamp"))
            if dt is None:
                continue
            dt = dt.astimezone(now.tzinfo).replace(second=0, microsecond=0)
            # Upstox timestamps identify the candle's opening minute. Do not
            # process it until its full 60-second interval has elapsed.
            if dt + timedelta(minutes=1) > now:
                continue
            if not self.in_session(dt):
                continue
            stamp = dt.isoformat()
            if self.last_timestamp and stamp <= self.last_timestamp:
                continue
            normalized = {
                "timestamp": stamp,
                "open": float(bar["open"]),
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "close": float(bar["close"]),
                "volume": float(bar.get("volume") or 0),
            }
            self.process_bar(normalized)
            completed += 1

        if completed:
            logger.info(
                "[tradeedge] completed candles processed instrument=%s count=%d last=%s",
                self.instrument, completed, self.last_timestamp,
            )
        return completed

    def run(self):
        logger.info(
            "[tradeedge] intraday polling worker started instrument=%s interval_seconds=%d",
            self.instrument, self.poll_interval_seconds,
        )
        while not self.stop_event.is_set():
            cycle_started = time.monotonic()
            try:
                now = datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata")))
                if not self.in_session(now):
                    logger.info(
                        "[tradeedge] market session ended; polling worker exiting instrument=%s time=%s",
                        self.instrument, now.isoformat(),
                    )
                    break
                self.poll_completed_candles()
                if not self.in_session(datetime.now(now.tzinfo)):
                    logger.info(
                        "[tradeedge] market session ended during poll; skipping post-session work instrument=%s",
                        self.instrument,
                    )
                    break
                self.last_error = None
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("[tradeedge] intraday candle poll failed instrument=%s", self.instrument)

            try:
                self.dispatch_alerts()
                if time.monotonic() - self.last_renewal >= 15:
                    if not self.repo.renew():
                        self.ready = False
                        self.status_value = "lease_lost"
                        self.stop_event.set()
                        logger.error("[tradeedge] lease lost; polling stopped instrument=%s", self.instrument)
                    self.last_renewal = time.monotonic()
            except Exception:
                logger.exception("[tradeedge] polling worker maintenance failed")
                self.ready = False
                self.status_value = "error"
                self.stop_event.set()

            elapsed = time.monotonic() - cycle_started
            self.stop_event.wait(max(0.0, self.poll_interval_seconds - elapsed))
        logger.info("[tradeedge] intraday polling worker stopped instrument=%s", self.instrument)

    def process_bar(self, bar):
        now = datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata")))
        if not self.in_session(now):
            logger.debug("[tradeedge] candle processing skipped outside market session instrument=%s", self.instrument)
            return
        with self.lock:
            if self.bars and bar["timestamp"] <= self.bars[-1]["timestamp"]:
                return
            self.bars.append(bar)
            factor = 7.0 if getattr(config, "TRADEEDGE_TREND_CLOUD_PERIOD", "New") == "Long term" else 4.0
            series = calculate_series(list(self.bars), trend_cloud_factor=factor)
            current, previous = series[-1], series[-2] if len(series) > 1 else None
            signal = detect_signal(current, previous, self.filters()) if previous else None
            events = self.lifecycle.on_bar(current, signal)
            self.latest = current
            self.last_timestamp = bar["timestamp"]
            self.repo.save_bar(self.instrument, bar)
            for event in events:
                event.update({k: current.get(k) for k in
                              ("rsi", "ema150", "ema250", "hma55", "macd_hist", "adx", "trend_state")})
                event.update({
                    "instrument_key": self.instrument,
                    "trading_symbol": self.instrument_meta.get("trading_symbol") or self.instrument,
                    "underlying": self.instrument_meta.get("underlying") or "NIFTY",
                    "strike": self.instrument_meta.get("strike_price"),
                    "type": self.instrument_meta.get("strike_type"),
                    "expiry": self.instrument_meta.get("expiry"),
                })
                self.repo.record_event(self.instrument, event)
            self.repo.save_state(self.lifecycle.snapshot(), current)
            logger.info("[tradeedge] closed candle=%s close=%.2f signal=%s events=%d",
                        bar["timestamp"], bar["close"], signal["signal"] if signal else "none", len(events))

    def dispatch_alerts(self):
        now = datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata")))
        if not self.in_session(now):
            return
        if not getattr(config, "TRADEEDGE_TELEGRAM_ENABLED", True):
            return
        for event in self.repo.pending(self.instrument):
            try:
                from services.telegram_service import telegram_service
                ok = telegram_service.send_message(
                    "XM-TRADEEDGE PRO", _format_alert(event),
                    level="SUCCESS" if event.get("event_type") == "ENTRY" else "INFO")
                self.repo.mark_alert(event["event_key"], bool(ok),
                                     None if ok else "telegram_disabled_or_send_failed")
            except Exception as exc:
                logger.exception("[tradeedge] Telegram dispatch failed key=%s", event.get("event_key"))
                self.repo.mark_alert(event["event_key"], False, type(exc).__name__)

    def notify(self, title, message, level="INFO"):
        if not getattr(config, "TRADEEDGE_TELEGRAM_ENABLED", True):
            return
        try:
            from services.telegram_service import telegram_service
            telegram_service.send_message(title, message, level=level)
        except Exception:
            logger.exception("[tradeedge] lifecycle notification failed")

    def status_indicators(self):
        return dict(self.latest)

    def active_trade(self):
        trade = self.lifecycle.snapshot().get("active_trade")
        if not trade:
            return None
        return {
            **trade,
            "instrument_key": self.instrument,
            "trading_symbol": self.instrument_meta.get("trading_symbol") or self.instrument,
            "underlying": self.instrument_meta.get("underlying") or "NIFTY",
            "strike": self.instrument_meta.get("strike_price"),
            "type": self.instrument_meta.get("strike_type"),
            "expiry": self.instrument_meta.get("expiry"),
        }

    def signals(self, limit=100):
        try:
            return self.repo.signals(max(1, min(int(limit), 500)), [self.instrument])
        except Exception:
            logger.exception("[tradeedge] signal history read failed")
            return []

    def rebuild(self):
        if not self.ready:
            return {"status": "not_ready", "detail": self.status_value}
        try:
            with self.lock:
                count = self.rebuild_history()
            return {"status": "ok", "bars": count, "last_candle": self.last_timestamp}
        except Exception as exc:
            logger.exception("[tradeedge] manual rebuild failed")
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {"status": "error", "detail": self.last_error}

    def stop(self):
        self.ready = False
        self.stop_event.set()
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=10)
        worker_alive = bool(self.worker and self.worker.is_alive())
        self.worker = None
        self.status_value = "worker_stuck" if worker_alive else "stopped"
        if worker_alive:
            logger.error("[tradeedge] worker did not stop; lease retained until expiry")
        elif self.lease_acquired:
            self.repo.release()
            self.lease_acquired = False
            self.repo.close()
        elif self.repo.client is not None:
            self.repo.close()
        logger.info("[tradeedge] stopped status=%s", self.status_value)



class MultiInstrumentTradeEdgeEngine:
    """Coordinates independent REST-polled index and CE/PE candle engines.

    Option contracts are selected once per IST trading day and persisted.
    Every contract owns a separate polling worker, strategy lifecycle and
    Mongo lease. No order execution is performed.
    """
    def __init__(self):
        self.index_engine = TradeEdgeEngine()
        self.option_engines = {}
        self.selection = None
        self.selection_day = None
        self.status_value = "stopped"
        self.last_option_error = None
        self._controller_stop = threading.Event()
        self._controller_thread = None
        self._lock = threading.RLock()

    def _today(self):
        return datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata"))).date().isoformat()

    def _first_candle(self):
        today = self._today()
        for bar in list(self.index_engine.bars):
            dt = parse_time(bar.get("timestamp"))
            if dt and dt.date().isoformat() == today and dt.strftime("%H:%M") == "09:15":
                return bar
        return None

    def _load_or_select_pair(self):
        today = self._today()
        saved = self.index_engine.repo.get_option_selection(today)
        if saved:
            self.selection_day = today
            return saved
        first = self._first_candle()
        if not first:
            return None
        average = (float(first["high"]) + float(first["low"])) / 2.0
        from services.tradeedge.option_selector import resolve_option_pair
        from services.instrument_search_service import search_instrument_registry
        selection = resolve_option_pair(average, search_instrument_registry)
        selection.update({
            "first_candle_timestamp": first["timestamp"],
            "first_candle_high": float(first["high"]),
            "first_candle_low": float(first["low"]),
            "first_candle_average": average,
            "selection_source": "NIFTY_09:15_FIRST_CANDLE",
        })
        self.index_engine.repo.save_option_selection(today, selection)
        self.selection_day = today
        logger.info(
            "[tradeedge] daily option pair selected date=%s average=%.2f strike=%s expiry=%s CE=%s PE=%s",
            today, average, selection["strike"], selection["expiry"],
            selection["ce"]["instrument_key"], selection["pe"]["instrument_key"],
        )
        self.index_engine.notify(
            "XM-TradeEdgePro · Option Pair Selected",
            f"Underlying: NIFTY 50\nFirst candle average: {average:,.2f}\nSelected strike: {selection['strike']}\nExpiry: {selection['expiry']}\nCE: {selection['ce']['trading_symbol']}\nPE: {selection['pe']['trading_symbol']}\nSelection is fixed for this trading day.",
            "INFO",
        )
        return selection

    def _start_option(self, side, meta):
        if self._controller_stop.is_set():
            raise RuntimeError("TradeEdge is shutting down; option start cancelled")
        key = str(meta.get("instrument_key") or "").strip()
        if not key:
            raise RuntimeError(f"{side} instrument search returned an empty instrument_key")
        existing = self.option_engines.get(key)
        if existing and existing.ready:
            return existing
        engine = existing or TradeEdgeEngine(key, meta)
        started = engine.start()
        if not started:
            raise RuntimeError(
                f"{side} engine could not start for {key}: {engine.status_value} "
                f"({engine.last_error or 'history warm-up or lease unavailable'})"
            )
        self.option_engines[key] = engine
        logger.info(
            "[tradeedge] option engine running side=%s symbol=%s key=%s bars=%d",
            side, meta.get("trading_symbol"), key, len(engine.bars),
        )
        return engine

    def _try_start_options(self):
        if self._controller_stop.is_set():
            return False
        with self._lock:
            selection = self._load_or_select_pair()
            if not selection:
                self.status_value = "waiting_first_candle"
                return False
            self.selection = selection
            failures = []
            for side in ("ce", "pe"):
                meta = selection.get(side) or {}
                key = str(meta.get("instrument_key") or "")
                try:
                    self._start_option(side.upper(), meta)
                except Exception as exc:
                    failures.append(f"{side.upper()}: {type(exc).__name__}: {exc}")
                    logger.exception("[tradeedge] option engine start failed side=%s key=%s", side, key)
            if failures:
                message = "; ".join(failures)
                if message != self.last_option_error:
                    self.index_engine.notify(
                        "XM-TradeEdgePro · Option Engine Warning",
                        message,
                        "ERROR",
                    )
                self.last_option_error = message
                self.status_value = "options_partial"
                return False
            self.last_option_error = None
            self.status_value = "running"
            return True

    def _stop_option_engines(self):
        for key, engine in list(self.option_engines.items()):
            try:
                engine.stop()
            except Exception:
                logger.exception("[tradeedge] daily option rollover stop failed key=%s", key)
        self.option_engines.clear()

    def _controller(self):
        while not self._controller_stop.is_set():
            try:
                now = datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata")))
                if not self.index_engine.in_session(now):
                    logger.info(
                        "[tradeedge] option controller exiting outside market session time=%s",
                        now.isoformat(),
                    )
                    break
                today = self._today()
                if self.selection_day and self.selection_day != today:
                    logger.info(
                        "[tradeedge] trading-day rollover old_day=%s new_day=%s; rotating option contracts",
                        self.selection_day, today,
                    )
                    self._stop_option_engines()
                    self.selection = None
                    self.selection_day = None
                    self.last_option_error = None
                    self.status_value = "waiting_first_candle"
                if self._try_start_options():
                    logger.debug("[tradeedge] daily CE/PE engines remain ready day=%s", today)
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                if message != self.last_option_error:
                    self.index_engine.notify(
                        "XM-TradeEdgePro · Option Selection Failed",
                        message,
                        "ERROR",
                    )
                self.last_option_error = message
                self.status_value = "options_error"
                logger.exception("[tradeedge] option selection/recovery cycle failed")
            self._controller_stop.wait(30)
        logger.info("[tradeedge] option controller stopped")

    def start(self):
        if not getattr(config, "TRADEEDGE_ENABLED", False):
            self.status_value = "disabled"
            return False
        now = datetime.now(ZoneInfo(getattr(config, "TRADEEDGE_TIMEZONE", "Asia/Kolkata")))
        if not self.index_engine.in_session(now):
            self.status_value = "outside_market_hours"
            logger.info(
                "[tradeedge] multi-instrument start skipped outside market session time=%s",
                now.isoformat(),
            )
            return False
        if self.index_engine.ready and self._controller_thread and self._controller_thread.is_alive():
            return True
        if not self.index_engine.ready:
            self.status_value = "starting"
            if not self.index_engine.start():
                self.status_value = self.index_engine.status_value
                return False
        self._controller_stop.clear()
        try:
            self._try_start_options()
        except Exception as exc:
            self.last_option_error = f"{type(exc).__name__}: {exc}"
            self.status_value = "options_error"
            logger.exception("[tradeedge] option pair initialization failed; index engine remains active")
        self._controller_thread = threading.Thread(
            target=self._controller, name="xm-tradeedge-option-selector", daemon=True
        )
        self._controller_thread.start()
        return True

    def status(self):
        index_status = self.index_engine.status()
        options = [engine.status() for engine in self.option_engines.values()]
        return {
            "enabled": bool(getattr(config, "TRADEEDGE_ENABLED", False)),
            "status": self.status_value if self.index_engine.ready else index_status["status"],
            "ready": bool(index_status.get("ready") and self.selection and len(options) == 2 and all(x.get("ready") for x in options)),
            "timeframe": "1m",
            "signal_mode": "completed_rest_candle",
            "data_mode": "upstox_v3_intraday_poll",
            "poll_interval_seconds": self.index_engine.poll_interval_seconds,
            "recovery_mode": "rebuild",
            "index": index_status,
            "option_selection": self.selection,
            "options": options,
            "last_option_error": self.last_option_error,
        }

    def status_indicators(self, instrument_key=None):
        if not instrument_key or instrument_key == self.index_engine.instrument:
            return self.index_engine.status_indicators()
        engine = self.option_engines.get(instrument_key)
        if not engine:
            raise KeyError(f"TradeEdge instrument is not active: {instrument_key}")
        return engine.status_indicators()

    def active_trade(self, instrument_key=None):
        if not instrument_key or instrument_key == self.index_engine.instrument:
            return self.index_engine.active_trade()
        engine = self.option_engines.get(instrument_key)
        return engine.active_trade() if engine else None

    def signals(self, limit=100):
        # This dedicated collection contains index and option ENTRY history,
        # including contracts that are no longer active after daily rollover.
        try:
            return self.index_engine.repo.signals(max(1, min(int(limit), 500)))
        except Exception as exc:
            # Keep database exception text/connection details out of logs.
            logger.warning(
                "[tradeedge] combined signal history read failed (%s)",
                type(exc).__name__,
            )
            return []

    def rebuild(self):
        results = {"index": self.index_engine.rebuild(), "options": {}}
        for key, engine in list(self.option_engines.items()):
            results["options"][key] = engine.rebuild()
        failed = [v for v in [results["index"], *results["options"].values()] if v.get("status") != "ok"]
        return {"status": "error" if failed else "ok", "results": results}

    def stop(self):
        self._controller_stop.set()
        thread = self._controller_thread
        if thread and thread.is_alive():
            thread.join(timeout=5)
        self._controller_thread = None
        for engine in list(self.option_engines.values()):
            try:
                engine.stop()
            except Exception:
                logger.exception("[tradeedge] option engine shutdown failed key=%s", engine.instrument)
        self.option_engines.clear()
        self.index_engine.stop()
        self.selection = None
        self.selection_day = None
        self.status_value = "stopped"
        logger.info("[tradeedge] multi-instrument engine stopped")

    def status_indicators_all(self):
        result = {self.index_engine.instrument: self.index_engine.status_indicators()}
        for key, engine in self.option_engines.items():
            result[key] = engine.status_indicators()
        return result


tradeedge_engine = MultiInstrumentTradeEdgeEngine()
