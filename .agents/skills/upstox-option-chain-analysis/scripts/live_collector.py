#!/usr/bin/env python3
"""One-shot read-only collector for cron/systemd scheduling."""
from __future__ import annotations
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Any

import requests
from dotenv import load_dotenv
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[4]
SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SKILL / "services"))
sys.path.insert(0, str(SCRIPTS))

from event_calendar import ensure_event_indexes, ingest_feed_payload
from fetch_option_chain_analysis import INDEX_CONFIG, analyze_rows, fetch_live_upstox_chain, resolve_token
from snapshot_archive import archive_snapshot, build_snapshot, compatible_snapshots, ensure_snapshot_indexes

TIMEOUT_SECONDS = 15

def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items() if key != "_id"}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value

def _snapshot_delta(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    if not previous:
        return {"status": "unavailable", "reason": "no_previous_snapshot"}
    if not compatible_snapshots(current, previous):
        return {"status": "unavailable", "reason": "incompatible_index_expiry_instrument_or_strike_range"}
    old_rows = {
        float(row["strike"]): row for row in previous.get("rows", [])
        if isinstance(row, dict) and row.get("strike") is not None
    }
    changes = []
    for row in current.get("rows", []):
        if not isinstance(row, dict) or row.get("strike") is None:
            continue
        old = old_rows.get(float(row["strike"]))
        if old is None:
            continue
        item: dict[str, Any] = {"strike": float(row["strike"])}
        for side in ("ce", "pe"):
            for field, label in (("oi", "oi_change"), ("iv", "iv_change"), ("ltp", "premium_change")):
                new_value, old_value = row.get(f"{side}_{field}"), old.get(f"{side}_{field}")
                item[f"{side}_{label}"] = (
                    round(float(new_value) - float(old_value), 6)
                    if isinstance(new_value, (int, float)) and not isinstance(new_value, bool)
                    and isinstance(old_value, (int, float)) and not isinstance(old_value, bool)
                    else None
                )
        changes.append(item)
    old_time = datetime.fromisoformat(previous["captured_at"])
    new_time = datetime.fromisoformat(current["captured_at"])
    return {
        "status": "ok",
        "previous_snapshot_id": previous.get("_id"),
        "previous_captured_at": previous.get("captured_at"),
        "elapsed_seconds": (new_time - old_time).total_seconds(),
        "rows": changes,
        "missing_values_remain_null": True,
    }

def _ingest_configured_feeds(collection: Any) -> dict[str, int]:
    raw = os.getenv("MARKET_EVENT_FEEDS_JSON", "").strip()
    if not raw:
        return {"feeds": 0, "inserted": 0, "duplicates": 0, "rejected": 0}
    feeds = json.loads(raw)
    if not isinstance(feeds, list):
        raise ValueError("MARKET_EVENT_FEEDS_JSON must be a JSON array.")
    totals = {"feeds": 0, "inserted": 0, "duplicates": 0, "rejected": 0}
    for feed in feeds:
        if not isinstance(feed, dict) or not isinstance(feed.get("url"), str):
            raise ValueError("Each event feed must contain a URL.")
        url = feed["url"].strip()
        if not url.startswith("https://"):
            raise ValueError("Event feed URLs must use HTTPS.")
        response = requests.get(url, headers={"Accept": "application/json"}, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        result = ingest_feed_payload(response.json(), feed_url=url, collection=collection)
        totals["feeds"] += 1
        for key in ("inserted", "duplicates", "rejected"):
            totals[key] += result[key]
    return totals

def _write_json(snapshot: dict[str, Any], base_dir: Path) -> tuple[Path, Path]:
    base_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(snapshot["captured_at"]).strftime("%Y%m%dT%H%M%S%fZ")
    timestamped = base_dir / f"{snapshot['index'].lower()}_{snapshot['expiry']}_{stamp}.json"
    latest = base_dir / f"{snapshot['index'].lower()}_{snapshot['expiry']}_latest.json"
    payload = json.dumps(_json_safe(snapshot), indent=2, ensure_ascii=False, allow_nan=False)
    for destination in (timestamped, latest):
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        temporary.write_text(payload + "\n", encoding="utf-8")
        temporary.replace(destination)
    return timestamped, latest

def main() -> int:
    load_dotenv(ROOT / ".env", override=False)
    mongo_url = os.getenv("MONGO_URL", "").strip()
    if not mongo_url:
        raise RuntimeError("MONGO_URL is required.")
    index = os.getenv("LIVE_INDEX", "NIFTY").strip().upper()
    expiry = os.getenv("LIVE_EXPIRY", "nearest").strip()
    if index not in INDEX_CONFIG:
        raise ValueError(f"Unsupported LIVE_INDEX: {index}")

    token = resolve_token()
    spot, resolved_expiry, rows, session = fetch_live_upstox_chain(index, expiry, token)
    analysis = analyze_rows(index, resolved_expiry, spot, rows, session_meta=session)
    captured = datetime.now(timezone.utc)
    snapshot = build_snapshot(
        index=index,
        instrument_key=INDEX_CONFIG[index]["instrument_key"],
        expiry=resolved_expiry,
        spot=spot,
        rows=rows,
        analysis=analysis,
        captured_at=captured,
    )
    snapshot["session"] = session
    snapshot["analysis"] = analysis
    database = os.getenv("MARKET_DATA_DATABASE", "REAL_TIME_TRADING_SIGNAL")
    snapshot_collection_name = os.getenv("MARKET_SNAPSHOTS_COLLECTION", "market_option_chain_snapshots")
    event_collection_name = os.getenv("MARKET_EVENTS_COLLECTION", "market_events")
    output_dir = Path(os.getenv("LIVE_SNAPSHOT_DIR", str(ROOT / "data" / "option_chain_live"))).expanduser()

    client = MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
    try:
        client.admin.command("ping")
        db = client[database]
        snapshots, events = db[snapshot_collection_name], db[event_collection_name]
        ensure_snapshot_indexes(snapshots)
        ensure_event_indexes(events)
        previous = snapshots.find_one(
            {"index": index, "expiry": resolved_expiry, "instrument_key": INDEX_CONFIG[index]["instrument_key"]},
            sort=[("captured_at", -1)],
        )
        snapshot["snapshot_delta"] = _snapshot_delta(snapshot, previous)
        refresh_minutes = max(1, int(os.getenv("MARKET_EVENT_REFRESH_EVERY_MINUTES", "5")))
        if captured.minute % refresh_minutes == 0:
            try:
                snapshot["event_ingestion"] = {"status": "ok", **_ingest_configured_feeds(events)}
            except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
                snapshot["event_ingestion"] = {"status": "error", "error": str(exc)}
        else:
            snapshot["event_ingestion"] = {
                "status": "skipped", "reason": "refresh_interval",
                "refresh_every_minutes": refresh_minutes,
            }
        snapshot_id = archive_snapshot(snapshots, snapshot)
        timestamped, latest = _write_json(snapshot, output_dir)
        print(json.dumps({
            "status": "ok", "read_only": True, "snapshot_id": snapshot_id,
            "index": index, "expiry": resolved_expiry, "captured_at": snapshot["captured_at"],
            "spot_validation": snapshot.get("spot_validation", {}).get("status", "UNAVAILABLE"),
            "delta_status": snapshot["snapshot_delta"]["status"],
            "event_ingestion": snapshot["event_ingestion"],
            "timestamped_json": str(timestamped), "latest_json": str(latest),
            "database": database, "snapshot_collection": snapshot_collection_name,
        }, indent=2))
        return 0
    finally:
        client.close()

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"status": "error", "read_only": True, "error": str(exc)}))
        raise SystemExit(1)
