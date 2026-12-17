"""Persist isolation snapshots and per-instrument minute OHLC history."""
import json
import os
import re
from datetime import datetime

from core.config import ISOLATED_STORAGE_FILE, CANDLES_STORAGE_DIR


def _json_default(value):
    return value.isoformat() if isinstance(value, datetime) else str(value)


def save_isolated_instruments(document: dict) -> str:
    path = ISOLATED_STORAGE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2, default=_json_default)
        handle.write("\n")
    os.replace(temporary, path)
    return str(path)


def load_isolated_instruments() -> dict | None:
    if not ISOLATED_STORAGE_FILE.exists():
        return None
    with ISOLATED_STORAGE_FILE.open("r", encoding="utf-8") as handle:
        document = json.load(handle)
    return document if isinstance(document, dict) else None


def _candle_file_path(trading_symbol: str):
    safe_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", str(trading_symbol)).strip(" ._")
    if not safe_name or safe_name in {".", ".."}:
        raise ValueError("Invalid trading_symbol for candle storage")
    return CANDLES_STORAGE_DIR / f"{safe_name}.json"


def save_instrument_candle(
    trading_symbol: str,
    instrument_key: str,
    trading_date: str,
    candle_start: datetime,
    candle_end: datetime,
    requested_at: datetime,
    quote: dict,
) -> str:
    """Append one completed-minute quote to that symbol's daily JSON file."""
    path = _candle_file_path(trading_symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "trading_date": trading_date,
        "trading_symbol": trading_symbol,
        "instrument_key": instrument_key,
        "interval": "1m",
        "candles": [],
    }
    if path.exists():
        with path.open("r", encoding="utf-8") as handle:
            existing = json.load(handle)
        if isinstance(existing, dict) and existing.get("trading_date") == trading_date:
            document = existing
            document.setdefault("candles", [])

    candle_end_text = candle_end.isoformat()
    if any(item.get("candle_end") == candle_end_text for item in document["candles"]):
        return str(path)

    previous_ohlc = quote.get("prev_ohlc")
    candle = {
        "candle_start": candle_start.isoformat(),
        "candle_end": candle_end_text,
        "requested_at": requested_at.isoformat(),
        "completed_ohlc": previous_ohlc,
        "completed_ohlc_source": "prev_ohlc",
        "live_ohlc": quote.get("live_ohlc"),
        "previous_ohlc": previous_ohlc,
        "last_price": quote.get("last_price"),
        "volume": quote.get("volume"),
        "raw_quote": quote,
    }
    document["candles"].append(candle)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2, default=_json_default)
        handle.write("\n")
    os.replace(temporary, path)
    return str(path)
