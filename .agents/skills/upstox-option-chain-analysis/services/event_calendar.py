"""Validated event-calendar ingestion with source attribution and deduplication.

Feed contract: a JSON object with an "events" list (or a top-level list).
Each event must provide title, scheduled_at, source_timestamp and source_url.
Timestamps must be ISO-8601 with an explicit UTC offset. A feed is never
treated as verified merely because it is reachable: source_status is retained
and verification_state defaults to source_attributed.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import re
from typing import Any


def _timestamp(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be ISO-8601") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone offset")
    return parsed.isoformat()


def _fingerprint(title: str, scheduled_at: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
    parsed = datetime.fromisoformat(scheduled_at)
    instant = parsed.astimezone(timezone.utc).isoformat()
    return sha256(f"{normalized}|{instant}".encode()).hexdigest()


def normalize_event(raw: dict[str, Any], *, feed_url: str,
                    captured_at: str | None = None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("event must be an object")
    title = raw.get("title")
    source_url = raw.get("source_url") or raw.get("url")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title is required")
    if not isinstance(source_url, str) or not source_url.startswith(("https://", "http://")):
        raise ValueError("source_url must be an HTTP(S) URL")
    scheduled_at = _timestamp(raw.get("scheduled_at"), "scheduled_at")
    source_timestamp = _timestamp(raw.get("source_timestamp"), "source_timestamp")
    status = raw.get("status", "scheduled")
    if status not in {"scheduled", "occurred", "cancelled", "postponed", "unknown"}:
        raise ValueError("unsupported event status")
    verification = raw.get("verification_state", "source_attributed")
    if verification not in {"source_attributed", "independently_verified", "unverified"}:
        raise ValueError("unsupported verification_state")
    fingerprint = _fingerprint(title.strip(), scheduled_at)
    return {
        "event_id": fingerprint,
        "dedupe_key": fingerprint,
        "title": title.strip(),
        "category": str(raw.get("category") or "unspecified"),
        "country": raw.get("country"),
        "affected_indices": raw.get("affected_indices", []),
        "scheduled_at": scheduled_at,
        "source_timestamp": source_timestamp,
        "source_url": source_url,
        "feed_url": feed_url,
        "source_status": str(raw.get("source_status") or "published"),
        "verification_state": verification,
        "status": status,
        "importance": raw.get("importance", "unspecified"),
        "expected_impact": raw.get("expected_impact", "undetermined"),
        "captured_at": captured_at or datetime.now().astimezone().isoformat(),
    }


def extract_events(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("events"), list):
        return payload["events"]
    raise ValueError('feed JSON must be a list or an object containing "events"')


def ingest_feed_payload(payload: Any, *, feed_url: str,
                        collection: Any) -> dict[str, int]:
    inserted = duplicates = rejected = 0
    for raw in extract_events(payload):
        try:
            event = normalize_event(raw, feed_url=feed_url)
        except (TypeError, ValueError):
            rejected += 1
            continue
        try:
            collection.insert_one(event)
            inserted += 1
        except Exception as exc:
            # Duplicate key is expected for an already-seen event; all other
            # persistence errors must propagate rather than silently lose data.
            if getattr(exc, "code", None) == 11000 or "duplicate" in str(exc).lower():
                duplicates += 1
            else:
                raise
    return {"inserted": inserted, "duplicates": duplicates, "rejected": rejected}


def ensure_event_indexes(collection: Any) -> None:
    collection.create_index("event_id", unique=True, name="uniq_event_id")
    collection.create_index([("scheduled_at", 1), ("category", 1)], name="event_schedule_category")
