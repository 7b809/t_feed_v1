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

    client.admin.command("ping")
    return client[MONGO_DB_NAME][MONGO_COLLECTION_NAME]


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


def load_isolation_instruments(trade_date_ist: str) -> dict[str, str]:
    """Resolve NIFTY spot, CE/PE legs, trigger index and trigger option keys."""
    instruments: dict[str, str] = {NIFTY_INDEX_KEY: "NIFTY 50"}
    collection = _get_collection()
    projection = {
        "instrument_key": 1,
        "trading_symbol": 1,
        "opposite_leg.instrument_key": 1,
        "opposite_leg.trading_symbol": 1,
        "trigger_index": 1,
        "trigger_instrument_key": 1,
        "trigger_trading_symbol": 1,
    }
    cursor = collection.find({"trade_date_ist": trade_date_ist}, projection=projection)

    event_count = 0
    for event in cursor:
        event_count += 1
        _add_instrument(instruments, event.get("instrument_key"), event.get("trading_symbol"))
        opposite = event.get("opposite_leg") or {}
        _add_instrument(instruments, opposite.get("instrument_key"), opposite.get("trading_symbol"))

        trigger_index = event.get("trigger_index")
        if isinstance(trigger_index, str):
            _add_instrument(instruments, trigger_index, _index_display_name(trigger_index))

        _add_instrument(
            instruments,
            event.get("trigger_instrument_key"),
            event.get("trigger_trading_symbol"),
        )

    print(
        f"  [MONGO] Read {event_count} isolation event(s) for {trade_date_ist}; "
        f"resolved {len(instruments)} unique instrument(s)"
    )
    return instruments
