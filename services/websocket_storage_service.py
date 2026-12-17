"""Thread-safe, atomic JSON event storage for each trading symbol."""
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from core.config import TIMEZONE, WEBSOCKET_STORAGE_DIR

_registry_lock = threading.Lock()
_storages = {}

def _now() -> datetime:
    return datetime.now(ZoneInfo(TIMEZONE))

def _safe_filename(symbol: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", symbol.strip()).strip("._")
    if not cleaned:
        raise ValueError("Trading symbol cannot produce a safe filename")
    return cleaned

class SymbolFeedStorage:
    def __init__(self, trading_symbol: str, instrument_key: str):
        self.trading_symbol = trading_symbol
        self.instrument_key = instrument_key
        self.path = WEBSOCKET_STORAGE_DIR / f"{_safe_filename(trading_symbol)}.json"
        self.lock = threading.RLock()
        self.data = self._load_or_initialize()

    def _load_or_initialize(self) -> dict:
        today = _now().date().isoformat()
        if self.path.exists():
            try:
                with self.path.open("r", encoding="utf-8") as handle:
                    existing = json.load(handle)
                if isinstance(existing, dict) and existing.get("trading_date") == today and isinstance(existing.get("events"), list):
                    existing["trading_symbol"] = self.trading_symbol
                    existing["instrument_key"] = self.instrument_key
                    return existing
            except (OSError, json.JSONDecodeError) as exc:
                # Preserve the corrupt prior file for diagnosis before starting today's clean feed.
                backup = self.path.with_suffix(self.path.suffix + ".corrupt")
                try:
                    os.replace(self.path, backup)
                except OSError:
                    raise RuntimeError(f"Cannot read or quarantine feed file {self.path}") from exc
        now = _now().isoformat()
        return {
            "trading_date": today,
            "trading_symbol": self.trading_symbol,
            "instrument_key": self.instrument_key,
            "created_at": now,
            "last_updated": now,
            "connection_count": {"xm_tradeedgepro": 0, "supertrend": 0},
            "event_count": 0,
            "events": [],
        }

    def increment_connection(self, indicator: str) -> None:
        with self.lock:
            counts = self.data.setdefault("connection_count", {})
            counts[indicator] = int(counts.get(indicator, 0)) + 1
            self._write_locked()

    def save(self, indicator: str, payload: dict, event_name: str | None = None) -> None:
        received_at = _now().isoformat()
        with self.lock:
            self.data["events"].append({
                "received_at_ist": received_at,
                "indicator": indicator,
                "event": event_name or payload.get("event", "unknown"),
                "data": payload,
            })
            self.data["event_count"] = len(self.data["events"])
            self._write_locked()

    def _write_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data["last_updated"] = _now().isoformat()
        temporary = self.path.with_name(self.path.name + f".{threading.get_ident()}.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(self.data, handle, ensure_ascii=False, indent=2, default=str)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

def get_symbol_storage(trading_symbol: str, instrument_key: str) -> SymbolFeedStorage:
    key = _safe_filename(trading_symbol)
    with _registry_lock:
        storage = _storages.get(key)
        today = _now().date().isoformat()
        if storage is None or storage.data.get("trading_date") != today:
            storage = SymbolFeedStorage(trading_symbol, instrument_key)
            _storages[key] = storage
        elif storage.instrument_key != instrument_key:
            raise ValueError(f"Trading symbol {trading_symbol!r} is already mapped to a different instrument key")
        return storage
