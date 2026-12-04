"""Read-only MCP tools for Antigravity's event-aware option analysis."""
from __future__ import annotations
import json
import os
from pathlib import Path
import sys
from typing import Any

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[4]
SERVICE_DIR = Path(__file__).resolve().parent
for entry in (ROOT, SERVICE_DIR):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))
load_dotenv(ROOT / ".env", override=False)
from market_history import event_by_id, event_radar, latest_snapshot, previous_snapshot, recent_breaking_news, snapshot_history, snapshots_near_event

mcp = FastMCP("algoapp-v2-market-readonly")

def _collections() -> tuple[MongoClient, Any, Any]:
    uri = os.getenv("MONGO_URL", "").strip()
    if not uri:
        raise RuntimeError("MONGO_URL is required for MCP market-data tools.")
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    database = client[os.getenv("MARKET_DATA_DATABASE", "REAL_TIME_TRADING_SIGNAL")]
    return (
        client,
        database[os.getenv("MARKET_SNAPSHOTS_COLLECTION", "market_option_chain_snapshots")],
        database[os.getenv("MARKET_EVENTS_COLLECTION", "market_events")],
    )

def _serialize(value: Any) -> str:
    def clean(item: Any) -> Any:
        if isinstance(item, dict):
            return {str(k): clean(v) for k, v in item.items()}
        if isinstance(item, list):
            return [clean(v) for v in item]
        if hasattr(item, "isoformat"):
            return item.isoformat()
        return item
    return json.dumps(clean(value), indent=2, ensure_ascii=False, default=str)

@mcp.tool()
def get_latest_market_snapshot(index: str = "NIFTY", expiry: str = "") -> str:
    """Return the newest archived option-chain snapshot for an index/expiry."""
    client, snapshots, _ = _collections()
    try:
        return _serialize(latest_snapshot(snapshots, index, expiry or None))
    finally:
        client.close()

@mcp.tool()
def get_previous_market_snapshot(index: str = "NIFTY", expiry: str = "") -> str:
    """Return the immediately preceding snapshot for the same index/expiry."""
    client, snapshots, _ = _collections()
    try:
        return _serialize(previous_snapshot(snapshots, index, expiry or None))
    finally:
        client.close()

@mcp.tool()
def get_market_snapshot_history(index: str = "NIFTY", expiry: str = "", limit: int = 30) -> str:
    """Return bounded recent snapshots; compare only compatible expiry/strike coverage."""
    client, snapshots, _ = _collections()
    try:
        return _serialize(snapshot_history(snapshots, index, expiry or None, limit))
    finally:
        client.close()

@mcp.tool()
def get_live_event_radar(index: str = "NIFTY", window_hours: int = 72) -> str:
    """Return source-attributed past, live and upcoming events around now."""
    client, _, events = _collections()
    try:
        return _serialize(event_radar(events, index=index, window_hours=window_hours))
    finally:
        client.close()

@mcp.tool()
def get_past_events(index: str = "NIFTY", window_hours: int = 168) -> str:
    """Return recent past events with source URL, timestamp and verification state."""
    client, _, events = _collections()
    try:
        return _serialize(event_radar(events, index=index, window_hours=window_hours)["past"])
    finally:
        client.close()

@mcp.tool()
def get_upcoming_events(index: str = "NIFTY", window_hours: int = 168) -> str:
    """Return upcoming scheduled events with source URL, timestamp and verification state."""
    client, _, events = _collections()
    try:
        return _serialize(event_radar(events, index=index, window_hours=window_hours)["future"])
    finally:
        client.close()

@mcp.tool()
def get_breaking_market_news(instrument_key: str = "", hours: int = 48, limit: int = 100) -> str:
    """Return recent source-attributed breaking news, optionally filtered to one tracked instrument."""
    client, _, events = _collections()
    try:
        return _serialize(recent_breaking_news(events, instrument_key=instrument_key or None, hours=hours, limit=limit))
    finally:
        client.close()

@mcp.tool()
def get_event_market_context(event_id: str, index: str = "NIFTY", snapshot_limit: int = 120) -> str:
    """Return an event and nearby snapshots aligned to its known timestamp."""
    client, snapshots, events = _collections()
    try:
        event = event_by_id(events, event_id)
        if not event:
            return _serialize({"status": "not_found", "event_id": event_id})
        reference_time = event.get("scheduled_at") or event.get("published_at") or event.get("source_timestamp")
        reference_kind = (
            "scheduled_at" if event.get("scheduled_at")
            else "published_at" if event.get("published_at")
            else "source_timestamp"
        )
        history = snapshots_near_event(
            snapshots, index, reference_time, limit=max(1, min(snapshot_limit, 500))
        ) if reference_time else []
        return _serialize({
            "event": event,
            "reference_time": reference_time,
            "reference_time_kind": reference_kind,
            "recent_market_snapshots": history,
            "interpretation_guardrail": (
                "Snapshots are aligned to scheduled time, publication time, or provider source timestamp as labelled. "
                "A provider source timestamp is not necessarily occurrence time; temporal association does not establish causation."
            ),
        })
    finally:
        client.close()

if __name__ == "__main__":
    mcp.run()
