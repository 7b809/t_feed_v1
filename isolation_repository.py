"""MongoDB instrument discovery for isolation_events.

Set MONGO_URL, MONGO_DB_NAME and MONGO_COLLECTION_NAME as deployment secrets.
"""
from __future__ import annotations

import os
import threading
from typing import Any

from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv()

MONGO_URL = os.getenv("MONGO_URL")
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME")
MONGO_COLLECTION_NAME = os.getenv("MONGO_COLLECTION_NAME")
NIFTY_INDEX_KEY = "NSE_INDEX|Nifty 50"
GIFT_NIFTY_INDEX_KEY = "GLOBAL_INDEX|SGX NIFTY"
MANDATORY_INSTRUMENTS = {
    NIFTY_INDEX_KEY: "NIFTY 50",
    GIFT_NIFTY_INDEX_KEY: "GIFT NIFTY",
}

_client: MongoClient | None = None
_client_lock = threading.Lock()


def _get_collection():
    global _client
    missing = [
        key for key, value in (
            ("MONGO_URL", MONGO_URL),
            ("MONGO_DB_NAME", MONGO_DB_NAME),
            ("MONGO_COLLECTION_NAME", MONGO_COLLECTION_NAME),
        ) if not value
    ]
    if missing:
        raise RuntimeError("Missing required deployment secrets: " + ", ".join(missing))

    with _client_lock:
        if _client is None:
            _client = MongoClient(
                MONGO_URL,
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000,
                socketTimeoutMS=10000,
            )
        client = _client

    # The collection's read operation establishes connectivity; avoid a
    # separate admin command on every polling cycle.
    return client[MONGO_DB_NAME][MONGO_COLLECTION_NAME]


def _is_index_key(key: Any) -> bool:
    """Return True only for exchange index instrument keys, never option contracts."""
    if not isinstance(key, str) or "|" not in key:
        return False
    segment = key.split("|", 1)[0].strip().upper()
    return segment.endswith("_INDEX")


def _add_instrument(target: dict[str, str], key: Any, symbol: Any) -> None:
    if not isinstance(key, str) or "|" not in key:
        return
    clean_symbol = symbol.strip() if isinstance(symbol, str) else ""
    target.setdefault(key, clean_symbol or key.split("|", 1)[-1])


def _index_display_name(key: str) -> str:
    name = key.split("|", 1)[-1]
    normalized = name.lower().replace(" ", "")
    if normalized == "nifty50":
        return "NIFTY 50"
    if normalized == "niftybank":
        return "NIFTY BANK"
    return name.upper()


def load_isolation_snapshot(trade_date_ist: str) -> dict[str, Any]:
    """Read today's isolation events once and return a deterministic event signature.

    This function is read-only: it performs a MongoDB find and never mutates the
    collection. The caller decides whether the returned snapshot differs from
    its locally persisted copy.
    """
    import hashlib
    import json

    instruments: dict[str, str] = dict(MANDATORY_INSTRUMENTS)
    collection = _get_collection()
    projection = {
        "_id": 1,
        "instrument_key": 1,
        "trading_symbol": 1,
        "opposite_leg.instrument_key": 1,
        "opposite_leg.trading_symbol": 1,
        "trigger_index": 1,
        "trigger_instrument_key": 1,
        "trigger_trading_symbol": 1,
    }
    events_for_signature = []
    event_count = 0

    cursor = collection.find({"trade_date_ist": trade_date_ist}, projection=projection)
    for event in cursor:
        event_count += 1
        opposite = event.get("opposite_leg") or {}
        trigger_index = event.get("trigger_index")

        _add_instrument(instruments, event.get("instrument_key"), event.get("trading_symbol"))
        _add_instrument(instruments, opposite.get("instrument_key"), opposite.get("trading_symbol"))

        # The underlying trigger index is part of the monitored universe.
        if _is_index_key(trigger_index):
            _add_instrument(instruments, trigger_index, _index_display_name(trigger_index))

        # A trigger instrument is included only when it is itself an index key.
        # Option contracts used as trigger/context metadata are intentionally excluded.
        trigger_instrument_key = event.get("trigger_instrument_key")
        include_trigger_instrument = _is_index_key(trigger_instrument_key)
        if include_trigger_instrument:
            _add_instrument(
                instruments,
                trigger_instrument_key,
                event.get("trigger_trading_symbol"),
            )

        events_for_signature.append({
            "_id": str(event.get("_id", "")),
            "instrument_key": event.get("instrument_key"),
            "trading_symbol": event.get("trading_symbol"),
            "opposite_leg": {
                "instrument_key": opposite.get("instrument_key"),
                "trading_symbol": opposite.get("trading_symbol"),
            },
            "trigger_index": trigger_index,
            "trigger_instrument_key": trigger_instrument_key if include_trigger_instrument else None,
            "trigger_trading_symbol": event.get("trigger_trading_symbol") if include_trigger_instrument else None,
        })

    events_for_signature.sort(key=lambda item: item["_id"])
    canonical = json.dumps(events_for_signature, sort_keys=True, separators=(",", ":"), default=str)
    signature = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    return {
        "trade_date_ist": trade_date_ist,
        "signature": signature,
        "event_count": event_count,
        "instruments": instruments,
    }
