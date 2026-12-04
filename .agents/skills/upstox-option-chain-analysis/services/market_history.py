"""Read-only MongoDB queries used by the MCP analysis server."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from typing import Any

def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)

def latest_snapshot(collection: Any, index: str, expiry: str | None = None) -> dict[str, Any] | None:
    query: dict[str, Any] = {"index": index.upper()}
    if expiry:
        query["expiry"] = expiry
    return collection.find_one(query, sort=[("captured_at", -1)])

def previous_snapshot(collection: Any, index: str, expiry: str | None = None) -> dict[str, Any] | None:
    query: dict[str, Any] = {"index": index.upper()}
    if expiry:
        query["expiry"] = expiry
    cursor = collection.find(query).sort("captured_at", -1).skip(1).limit(1)
    return next(iter(cursor), None)

def snapshot_history(collection: Any, index: str, expiry: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    query: dict[str, Any] = {"index": index.upper()}
    if expiry:
        query["expiry"] = expiry
    return list(collection.find(query).sort("captured_at", -1).limit(max(1, min(int(limit), 500))))

def event_radar(collection: Any, *, index: str | None = None, window_hours: int = 72,
                now: datetime | None = None, limit: int = 500) -> dict[str, list[dict[str, Any]]]:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    hours = max(1, min(int(window_hours), 24 * 30))
    start, end = current - timedelta(hours=hours), current + timedelta(hours=hours)
    past: list[dict[str, Any]] = []
    live: list[dict[str, Any]] = []
    future: list[dict[str, Any]] = []
    for event in collection.find({}).limit(max(1, min(int(limit), 2000))):
        affected = event.get("affected_indices") or []
        if index and affected and index.upper() not in [str(item).upper() for item in affected]:
            continue
        scheduled = _parse_time(event.get("scheduled_at"))
        if scheduled is None or scheduled < start or scheduled > end:
            continue
        if event.get("status") in {"cancelled", "postponed"}:
            continue
        distance_seconds = (scheduled - current).total_seconds()
        if abs(distance_seconds) <= 15 * 60 and event.get("status") in {"scheduled", "occurred"}:
            live.append(event)
        elif distance_seconds < 0:
            past.append(event)
        else:
            future.append(event)
    past.sort(key=lambda item: _parse_time(item.get("scheduled_at")) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    live.sort(key=lambda item: _parse_time(item.get("scheduled_at")) or datetime.min.replace(tzinfo=timezone.utc))
    future.sort(key=lambda item: _parse_time(item.get("scheduled_at")) or datetime.min.replace(tzinfo=timezone.utc))
    return {"past": past, "live": live, "future": future}

def event_by_id(collection: Any, event_id: str) -> dict[str, Any] | None:
    return collection.find_one({"event_id": event_id})


def snapshots_near_event(collection: Any, index: str, scheduled_at: Any,
                         *, hours: int = 72, limit: int = 120) -> list[dict[str, Any]]:
    """Return snapshots within a bounded window around an event's scheduled time."""
    event_time = _parse_time(scheduled_at)
    if event_time is None:
        return []
    radius = timedelta(hours=max(1, min(int(hours), 24 * 14)))
    candidates = snapshot_history(collection, index, None, max(1, min(int(limit), 500)))
    selected = []
    for snapshot in candidates:
        captured = _parse_time(snapshot.get("captured_at"))
        if captured is not None and event_time - radius <= captured <= event_time + radius:
            selected.append(snapshot)
    selected.sort(key=lambda item: item.get("captured_at", ""))
    return selected

\ndef recent_breaking_news(collection: Any, *, instrument_key: str | None = None, hours: int = 48,
                         limit: int = 100, now: datetime | None = None) -> list[dict[str, Any]]:
    """Return recent instrument/global news without inventing an occurrence time."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = current - timedelta(hours=max(1, min(int(hours), 24 * 30)))
    cursor = collection.find({"event_type": "breaking_news"}).sort("published_at", -1).limit(max(1, min(int(limit), 500)))
    results = []
    for item in cursor:
        published = _parse_time(item.get("published_at") or item.get("source_timestamp"))
        if published is None or published < cutoff or published > current + timedelta(minutes=5):
            continue
        instruments = item.get("affected_instruments") or []
        if instrument_key and instruments and instrument_key not in instruments:
            continue
        results.append(item)
    return results
