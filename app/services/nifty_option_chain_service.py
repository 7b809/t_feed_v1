"""Scheduled NSE NIFTY 09:15-candle anchored option-chain snapshots."""
from __future__ import annotations
import json, logging, math, re, threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
import time as monotonic_time
from zoneinfo import ZoneInfo
from app.services.supertrend_calculator import calculate_supertrend
from app.services.xm_tradeedgepro_calculator import calculate_tradeedge_signals, parse_ts
from app.utils.time_utils import is_market_candle, is_market_open

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

class NoReferenceCandle(RuntimeError):
    """The required NSE NIFTY reference candle is not available yet."""

def normalize_symbol_filename(trading_symbol: str, instrument_key: str = "") -> str:
    """Normalize the Upstox trading_symbol into a safe JSON filename."""
    value = re.sub(r"[^A-Za-z0-9]+", "_", (trading_symbol or "").strip()).strip("_").upper()
    if not value:
        value = re.sub(r"[^A-Za-z0-9]+", "_", instrument_key).strip("_").upper()
    if not value:
        raise ValueError("Missing trading_symbol and instrument_key")
    return value[:160] + ".json"

def _expiry(record: dict[str, Any]) -> date | None:
    value = record.get("expiry_date") or record.get("expiry")
    if isinstance(value, (int, float)):
        try: return datetime.fromtimestamp(float(value) / 1000, timezone.utc).date()
        except (ValueError, OverflowError, OSError): return None
    if isinstance(value, datetime): return value.date()
    if isinstance(value, date): return value
    try: return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError): return None

def _ts(value: Any) -> datetime | None:
    parsed = parse_ts(value)
    return parsed.astimezone(IST) if parsed else None

def _confirmed_today(rows: list[dict], day: date, now: datetime, minutes: int, config) -> list[dict]:
    unique = {}
    for row in rows or []:
        stamp = _ts(row.get("timestamp"))
        if (stamp and stamp.date() == day and stamp + timedelta(minutes=minutes) <= now
                and is_market_candle(stamp, minutes, config)):
            unique[stamp.isoformat()] = dict(row)
    return sorted(unique.values(), key=lambda x: str(x.get("timestamp")))

def _nifty_reference_candle(rows: list[dict], day: date, now: datetime, config) -> dict | None:
    """Select only the configured 09:15-09:16 IST NIFTY candle."""
    target = time(config.option_chain_reference_candle_hour,
                  config.option_chain_reference_candle_minute)
    for row in _confirmed_today(rows, day, now, 1, config):
        stamp = _ts(row.get("timestamp"))
        if stamp and stamp.time().replace(tzinfo=None) == target:
            return row
    return None

def _merge(*groups: list[dict]) -> list[dict]:
    rows = {}
    for group in groups:
        for row in group or []:
            if row.get("timestamp") is not None: rows[str(row["timestamp"])] = row
    return sorted(rows.values(), key=lambda x: str(x.get("timestamp")))

def _today_signals(rows: list[dict], day: date, field: str) -> list[dict]:
    return [row for row in rows or [] if (stamp := _ts(row.get(field))) and stamp.date() == day]


def _option_instrument_metadata(instrument: dict[str, Any], day: date) -> dict[str, Any]:
    """Return catalog metadata only; never include market candles or indicator state."""
    return {
        "instrument_key": instrument.get("instrument_key"),
        "trading_symbol": instrument.get("trading_symbol"),
        "weekly": instrument.get("weekly"),
        "segment": instrument.get("segment"),
        "name": instrument.get("name"),
        "exchange": instrument.get("exchange"),
        "expiry": instrument.get("expiry_date") or instrument.get("expiry"),
        "instrument_type": instrument.get("instrument_type"),
        "asset_symbol": instrument.get("asset_symbol"),
        "underlying_symbol": instrument.get("underlying_symbol"),
        "asset_key": instrument.get("asset_key"),
        "underlying_key": instrument.get("underlying_key"),
        "strike_price": instrument.get("strike_price"),
        "lot_size": instrument.get("lot_size"),
        "minimum_lot": instrument.get("minimum_lot"),
        "freeze_quantity": instrument.get("freeze_quantity"),
        "exchange_token": instrument.get("exchange_token"),
        "tick_size": instrument.get("tick_size"),
        "qty_multiplier": instrument.get("qty_multiplier"),
    }


def _option_signal_payloads(
    instrument: dict[str, Any], day: date, xm_signals: list[dict],
    supertrend_1m: list[dict], supertrend_15m: list[dict],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build isolated XM-TradeEdgePro and Supertrend option signal documents."""
    metadata = _option_instrument_metadata(instrument, day)
    xm_payload = {
        "date": day.isoformat(),
        "instrument": metadata,
        "xm_tradeedgepro": {"signals": xm_signals},
    }
    supertrend_payload = {
        "date": day.isoformat(),
        "instrument": metadata,
        "supertrend": {
            "1minute": {"signals": supertrend_1m},
            "15minute": {"signals": supertrend_15m},
        },
    }
    return xm_payload, supertrend_payload

def _safe(value: Any) -> Any:
    if isinstance(value, dict): return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)): return [_safe(v) for v in value]
    if isinstance(value, (datetime, date)): return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value): return None
    return value

def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(_safe(payload), indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        try: tmp.unlink(missing_ok=True)
        except OSError: pass
        raise

class NiftyOptionChainService:
    """Selects nearest-expiry NIFTY options and persists today's indicator snapshots."""
    def __init__(self, config, instruments, upstox, notifier=None):
        self.config, self.instruments, self.upstox, self.notifier = config, instruments, upstox, notifier
        self.base = config.xm_tradeedgepro_state_path / "option_chain" / "nifty"
        self.supertrend_base = config.supertrend_state_path / "option_chain" / "nifty"
        self.lock = threading.Lock()
        self.cache_lock = threading.RLock()
        # A single process-wide request gate paces all option workers and retries.
        self.api_rate_lock = threading.Lock()
        self.next_api_request_at = 0.0
        self.active_date = None
        self.selected = []
        self.history = {}
        self.paths = {}
        self.supertrend_paths = {}
        self.day_dir = None
        self.supertrend_day_dir = None
        self.metadata = {}
        self.last_run = {"status": "not_started"}

    def _notify(self, status: str, result: dict) -> None:
        try:
            telegram = getattr(self.notifier, "telegram", None)
            if telegram:
                telegram.send(
                    f"📊 <b>NIFTY Option Chain — {status.upper()}</b>\n"
                    f"Date: <code>{result.get('trade_date', '—')}</code>\n"
                    f"NIFTY reference close: <code>{result.get('nifty_close', '—')}</code>\n"
                    f"Selected: <code>{result.get('selected_count', 0)}</code> "
                    f"Processed: <code>{result.get('processed_count', 0)}</code> "
                    f"Failed: <code>{result.get('failed_count', 0)}</code>"
                )
        except Exception: logger.exception("Option-chain Telegram notification failed")

    def _wait_for_api_slot(self) -> None:
        """Reserve a globally paced Upstox request slot across all option workers."""
        interval = float(self.config.option_chain_api_min_interval_seconds)
        if interval <= 0:
            return
        with self.api_rate_lock:
            now = monotonic_time.monotonic()
            scheduled = max(now, self.next_api_request_at)
            self.next_api_request_at = scheduled + interval
        delay = scheduled - now
        if delay > 0:
            threading.Event().wait(delay)

    def _api(self, method, *args):
        error = None
        for attempt in range(1, self.config.refresh_retries + 1):
            self._wait_for_api_slot()
            try: return method(*args)
            except Exception as exc:
                error = exc
                if attempt == self.config.refresh_retries: break
                delay = self.config.retry_backoff_seconds * attempt
                logger.warning("Option-chain API retry %d/%d after %.1fs: %s", attempt, self.config.refresh_retries, delay, exc)
                threading.Event().wait(delay)
        raise error

    def _nifty_reference_close(self, day: date):
        """Fetch the exact 09:15-09:16 NIFTY candle, retrying Upstox exposure delays."""
        interval = self.config.option_chain_reference_retry_interval_seconds
        window = self.config.option_chain_reference_retry_window_seconds
        attempts = max(1, (window + interval - 1) // interval + 1)
        for attempt in range(1, attempts + 1):
            now = datetime.now(IST)
            rows = self._api(self.upstox.intraday_minutes,
                             self.config.option_chain_reference_instrument_key, 1)
            candle = _nifty_reference_candle(rows, day, now, self.config)
            if candle is not None:
                close = float(candle["close"])
                if not math.isfinite(close) or close <= 0:
                    raise RuntimeError("Invalid NSE NIFTY 09:15 reference close")
                return close, str(candle["timestamp"]), attempt
            if attempt < attempts:
                logger.warning("NIFTY 09:15 candle not exposed date=%s attempt=%d/%d; retrying in %ss",
                               day, attempt, attempts, interval)
                threading.Event().wait(interval)
        raise NoReferenceCandle(
            f"NSE NIFTY 09:15-09:16 candle for {day} is unavailable after {attempts} fetch attempts"
        )

    @staticmethod
    def _is_option(row: dict) -> bool:
        underlying = str(row.get("underlying_symbol") or row.get("asset_symbol") or row.get("name") or "").upper()
        return (str(row.get("segment") or "").upper() == "NSE_FO"
                and underlying == "NIFTY"
                and str(row.get("instrument_type") or "").upper() in {"CE", "PE"})

    def _select(self, close: float, day: date):
        stats = {"catalog_records": 0, "nifty_options": 0, "expiry_valid": 0,
                 "within_range": 0, "strike_step": 0, "selected": 0}
        candidates, low, high = [], close - self.config.option_chain_range_points, close + self.config.option_chain_range_points
        for source in self.instruments.all().values():
            stats["catalog_records"] += 1
            row = dict(source)
            if not self._is_option(row): continue
            stats["nifty_options"] += 1
            expiry = _expiry(row)
            if expiry is None or expiry < day: continue
            stats["expiry_valid"] += 1
            try: strike = float(row["strike_price"])
            except (KeyError, TypeError, ValueError): continue
            if not math.isfinite(strike) or not low <= strike <= high: continue
            stats["within_range"] += 1
            if not math.isclose(strike / 50, round(strike / 50), abs_tol=1e-7): continue
            stats["strike_step"] += 1
            row["expiry_date"], row["strike_price"] = expiry.isoformat(), strike
            row["trading_symbol"] = str(row.get("trading_symbol") or row.get("name") or "")
            candidates.append(row)
        if not candidates: raise RuntimeError(f"No NIFTY options in range {low:.2f}..{high:.2f}")
        nearest = min(date.fromisoformat(row["expiry_date"]) for row in candidates)
        chosen = [row for row in candidates if row["expiry_date"] == nearest.isoformat()]
        chosen.sort(key=lambda x: (x["strike_price"], x["instrument_type"], x["instrument_key"]))
        unique, seen = [], set()
        for row in chosen:
            key = str(row.get("instrument_key") or "")
            if key and key not in seen: seen.add(key); unique.append(row)
        stats["selected"] = len(unique)
        return nearest, unique, stats, low, high

    def _historical(self, key: str):
        with self.cache_lock:
            if key in self.history: return self.history[key]
        days = max(self.config.supertrend_history_days, self.config.xm_tradeedgepro_warmup_days)
        data = {
            "1m": self._api(self.upstox.historical_window_minutes, key, days, 1),
            "15m": self._api(self.upstox.historical_window_minutes, key, self.config.supertrend_history_days, 15),
        }
        with self.cache_lock: self.history[key] = data
        return data

    def _process(self, instrument: dict, day: date, now: datetime):
        key = instrument["instrument_key"]
        history = self._historical(key)
        today_1m = _confirmed_today(self._api(self.upstox.intraday_minutes, key, 1), day, now, 1, self.config)
        today_15m = _confirmed_today(self._api(self.upstox.intraday_minutes, key, 15), day, now, 15, self.config)
        all_1m, all_15m = _merge(history["1m"], today_1m), _merge(history["15m"], today_15m)
        calculation_options = {
            "source": self.config.supertrend_source,
            "stoploss_mode": self.config.supertrend_stoploss_mode,
            "stoploss_atr_multiplier": self.config.supertrend_stoploss_atr_multiplier,
            "stoploss_percent": self.config.supertrend_stoploss_percent,
            "stoploss_fixed_ticks": self.config.supertrend_stoploss_fixed_ticks,
            "tick_size": float(instrument.get("tick_size") or self.config.supertrend_tick_size),
        }
        st1, _ = calculate_supertrend(
            all_1m, self.config.supertrend_period, self.config.supertrend_multiplier,
            self.config.supertrend_change_atr, **calculation_options,
        )
        st15, _ = calculate_supertrend(
            all_15m, self.config.supertrend_period, self.config.supertrend_multiplier,
            self.config.supertrend_change_atr, **calculation_options,
        )
        xm, _ = calculate_tradeedge_signals(
            all_1m, key, {**instrument, "underlying": "NIFTY",
                          "strike_type": instrument.get("instrument_type")}, day)
        xm_payload, supertrend_payload = _option_signal_payloads(
            instrument, day,
            _today_signals(xm, day, "timestamp_iso"),
            _today_signals(st1, day, "confirmed_time"),
            _today_signals(st15, day, "confirmed_time"),
        )
        # XM-TradeEdgePro and Supertrend are persisted independently. The XM
        # option document contains only instrument metadata and XM signals;
        # Supertrend option signals live under data/supertrend/option_chain.
        _atomic_json(self.paths[key], xm_payload)
        _atomic_json(self.supertrend_paths[key], supertrend_payload)
        return {"instrument_key": key, "file": self.paths[key].name,
                "candles_1m": len(today_1m), "candles_15m": len(today_15m)}

    def _write_meta(self):
        _atomic_json(self.day_dir / "meta_data.json", self.metadata)

    def run_daily(self, *, allow_after_market: bool = False):
        """Generate today's option-chain snapshots.

        Startup recovery may run after the market closes because the exact
        09:15 reference candle and completed intraday candles remain available.
        The normal scheduled invocation remains restricted to market hours.
        """
        if not self.config.option_chain_enabled: return {"status": "disabled"}
        started, day = datetime.now(IST), datetime.now(IST).date()
        selection_time = time(self.config.option_chain_selection_hour,
                              self.config.option_chain_selection_minute,
                              self.config.option_chain_selection_second)
        if (day.weekday() >= 5
                or started.time().replace(tzinfo=None) < selection_time
                or (not allow_after_market and not is_market_open(started, self.config))):
            return {"status": "outside_market_session"}
        if not self.lock.acquire(blocking=False): return {"status": "already_running"}
        date_folder = day.strftime("%Y%m%d")
        self.day_dir = self.base / date_folder
        self.supertrend_day_dir = self.supertrend_base / date_folder
        self.day_dir.mkdir(parents=True, exist_ok=True)
        self.supertrend_day_dir.mkdir(parents=True, exist_ok=True)
        try:
            logger.info("NSE NIFTY option-chain job started date=%s reference=%s",
                        day, self.config.option_chain_reference_instrument_key)
            self._notify("started", {"trade_date": day.isoformat()})
            close, reference_ts, reference_attempts = self._nifty_reference_close(day)
            expiry, selected, stats, low, high = self._select(close, day)
            self.selected, self.active_date = selected, day
            self.history.clear(); self.paths.clear(); self.supertrend_paths.clear()
            used = set()
            for row in selected:
                name = normalize_symbol_filename(row.get("trading_symbol", ""), row.get("instrument_key", ""))
                if name in used:
                    suffix = re.sub(r"[^A-Za-z0-9]", "", row["instrument_key"])[-10:]
                    name = name[:-5] + "_" + suffix + ".json"
                used.add(name)
                key = row["instrument_key"]
                self.paths[key] = self.day_dir / name
                self.supertrend_paths[key] = self.supertrend_day_dir / name
            self.metadata = {
                "trade_date": day.isoformat(),
                "scheduled_time": f"{selection_time.isoformat()} {self.config.market_timezone}",
                "status": "processing",
                "started_at": started.isoformat(),
                "nifty_reference": {
                    "instrument_key": self.config.option_chain_reference_instrument_key,
                    "candle_start_timestamp": reference_ts,
                    "candle_interval": "09:15-09:16",
                    "close": close,
                    "fetch_attempts": reference_attempts,
                    "fetched_at": datetime.now(IST).isoformat(),
                },
                "strike_range": {"minimum": low, "maximum": high, "basis": "NIFTY_09_15_CANDLE_CLOSE"},
                "expiry": {"selected_nearest_expiry": expiry.isoformat()},
                "filtering": {"segment": "NSE_FO", "underlying": "NIFTY", "option_types": ["CE", "PE"],
                              "strike_step": 50, "range_points_each_side": self.config.option_chain_range_points},
                "instrument_summary": {**stats, "rejected": stats["catalog_records"] - stats["selected"]},
                "data_processing": {"historical_days_1m": max(self.config.supertrend_history_days, self.config.xm_tradeedgepro_warmup_days),
                                    "historical_days_15m": self.config.supertrend_history_days,
                                    "historical_data_persisted": False},
                "indicators": {"supertrend": ["1m", "15m"], "xm_tradeedgepro": ["1m"]},
                "supertrend_parameters": {
                    "atr_period": self.config.supertrend_period,
                    "atr_multiplier": self.config.supertrend_multiplier,
                    "change_atr": self.config.supertrend_change_atr,
                    "source": self.config.supertrend_source,
                    "stoploss_mode": self.config.supertrend_stoploss_mode,
                    "stoploss_atr_multiplier": self.config.supertrend_stoploss_atr_multiplier,
                    "stoploss_percent": self.config.supertrend_stoploss_percent,
                    "stoploss_fixed_ticks": self.config.supertrend_stoploss_fixed_ticks,
                },
                "errors": [], "files": {},
            }
            self._write_meta()
            results, errors = [], []
            worker_count = max(1, min(self.config.option_chain_max_workers, len(selected)))
            logger.info("NIFTY option-chain parallel processing started instruments=%d workers=%d api_min_interval=%.3fs",
                        len(selected), worker_count, self.config.option_chain_api_min_interval_seconds)
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="nifty-option") as pool:
                futures = {pool.submit(self._process, row, day, datetime.now(IST)): row for row in selected}
                for index, future in enumerate(as_completed(futures), 1):
                    row = futures[future]
                    try:
                        results.append(future.result())
                        if self.config.verbose_logging:
                            logger.info(
                                "NIFTY option-chain progress %d/%d key=%s",
                                index, len(selected), row["instrument_key"],
                            )
                    except Exception as exc:
                        logger.exception("Option instrument processing failed key=%s", row.get("instrument_key"))
                        errors.append({"instrument_key": row.get("instrument_key"), "trading_symbol": row.get("trading_symbol"), "error": str(exc)[:500]})
            finished = datetime.now(IST)
            status = "success" if not errors else ("partial_success" if results else "failed")
            self.metadata.update({
                "status": status, "completed_at": finished.isoformat(),
                "duration_seconds": round((finished - started).total_seconds(), 3),
                "instrument_summary": {**stats, "processed": len(results), "failed": len(errors)},
                "data_processing": {**self.metadata["data_processing"],
                                    "today_1m_candles": sum(x["candles_1m"] for x in results),
                                    "today_15m_candles": sum(x["candles_15m"] for x in results)},
                "errors": errors, "files": {x["instrument_key"]: x["file"] for x in results},
            })
            self._write_meta()
            result = {"status": status, "trade_date": day.isoformat(), "nifty_close": close,
                      "reference_candle_timestamp": reference_ts,
                      "selected_count": len(selected), "processed_count": len(results), "failed_count": len(errors)}
            self.last_run = result
            logger.info("NIFTY option-chain job complete status=%s selected=%d processed=%d failed=%d",
                        status, len(selected), len(results), len(errors))
            self._notify(status, result)
            return result
        except NoReferenceCandle as exc:
            logger.warning("NIFTY option-chain initialization remains pending: %s", exc)
            self.last_run = {"status": "pending", "trade_date": day.isoformat(), "reason": str(exc)}
            self.metadata = {
                "trade_date": day.isoformat(), "status": "pending",
                "reference_instrument_key": self.config.option_chain_reference_instrument_key,
                "required_candle_start": f"{day.isoformat()}T09:15:00+05:30",
                "scheduled_fetch_time": selection_time.isoformat(),
                "started_at": started.isoformat(),
                "last_attempt_at": datetime.now(IST).isoformat(),
                "retry_on_next_scheduler_tick": True,
                "pending_reason": str(exc), "errors": [],
            }
            try: self._write_meta()
            except Exception: logger.exception("Could not write pending option-chain metadata")
            return self.last_run
        except Exception as exc:
            self.last_run = {"status": "failed", "trade_date": day.isoformat(), "error": str(exc)}
            logger.exception("NIFTY option-chain daily job failed")
            self.metadata = {"trade_date": day.isoformat(), "status": "failed",
                             "started_at": started.isoformat(), "completed_at": datetime.now(IST).isoformat(),
                             "errors": [{"error": str(exc)}]}
            try: self._write_meta()
            except Exception: logger.exception("Could not write failed option-chain metadata")
            self._notify("failed", {"trade_date": day.isoformat(), "failed_count": 1})
            raise
        finally:
            self.lock.release()

    def refresh_intraday(self):
        now = datetime.now(IST)
        if not self.config.option_chain_enabled:
            return {"status": "disabled"}
        if self.active_date != now.date():
            selection_time = time(self.config.option_chain_selection_hour,
                                  self.config.option_chain_selection_minute,
                                  self.config.option_chain_selection_second)
            if (self.last_run.get("status") in {"pending", "not_started"}
                    and is_market_open(now, self.config)
                    and now.time().replace(tzinfo=None) >= selection_time):
                return self.run_daily()
            return {"status": "not_active"}
        if not is_market_open(now, self.config):
            return {"status": "outside_market_hours"}
        if not self.lock.acquire(blocking=False): return {"status": "already_running"}
        try:
            results, errors = [], []
            started = datetime.now(IST)
            worker_count = max(1, min(self.config.option_chain_max_workers, len(self.selected)))
            logger.info(
                "NIFTY option-chain intraday refresh started instruments=%d workers=%d",
                len(self.selected), worker_count,
            )
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="nifty-option-refresh") as pool:
                futures = {pool.submit(self._process, row, now.date(), datetime.now(IST)): row for row in self.selected}
                for index, future in enumerate(as_completed(futures), 1):
                    row = futures[future]
                    try:
                        results.append(future.result())
                        if self.config.verbose_logging:
                            logger.info(
                                "NIFTY option-chain intraday progress %d/%d key=%s",
                                index, len(self.selected), row.get("instrument_key"),
                            )
                    except Exception as exc:
                        logger.warning("Option refresh failed instrument=%s error=%s", row.get("instrument_key"), exc)
                        errors.append({"instrument_key": row.get("instrument_key"), "error": str(exc)[:300]})
            self.metadata.update({"status": "success" if not errors else "partial_success",
                                  "last_intraday_refresh_at": now.isoformat(),
                                  "last_intraday_refresh_processed": len(results),
                                  "last_intraday_refresh_failed": len(errors),
                                  "last_intraday_refresh_errors": errors})
            self._write_meta()
            result = {"status": self.metadata["status"], "processed": len(results), "failed": len(errors)}
            logger.info(
                "NIFTY option-chain intraday refresh complete status=%s selected=%d processed=%d failed=%d duration=%.2fs",
                result["status"], len(self.selected), len(results), len(errors),
                (datetime.now(IST) - started).total_seconds(),
            )
            return result
        finally: self.lock.release()

    def status(self):
        return {"enabled": self.config.option_chain_enabled,
                "active_date": self.active_date.isoformat() if self.active_date else None,
                "selected_count": len(self.selected), "last_run": dict(self.last_run)}
