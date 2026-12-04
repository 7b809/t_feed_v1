"""Immutable market snapshot persistence and comparison compatibility rules."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Any
from uuid import uuid4


def build_snapshot(*, index: str, instrument_key: str, expiry: str,
                   spot: float, rows: list[dict[str, Any]],
                   analysis: dict[str, Any], captured_at: datetime | None = None) -> dict[str, Any]:
    timestamp = captured_at or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        raise ValueError("captured_at must be timezone-aware")
    strikes = [float(row["strike"]) for row in rows if isinstance(row, dict) and row.get("strike") is not None]
    if not strikes:
        raise ValueError("snapshot requires at least one strike row")
    # Preserve nulls: no historical OI/IV values are inferred or backfilled.
    canonical = json.dumps(
        {"index": index, "instrument_key": instrument_key, "expiry": expiry,
         "captured_at": timestamp.isoformat(), "rows": rows},
        sort_keys=True, separators=(",", ":"), default=str,
    )
    snapshot = {
        "_id": str(uuid4()),
        "snapshot_hash": sha256(canonical.encode()).hexdigest(),
        "schema_version": 1,
        "read_only": True,
        "index": index.upper(),
        "instrument_key": instrument_key,
        "expiry": expiry,
        "captured_at": timestamp.astimezone(timezone.utc).isoformat(),
        "spot": spot,
        "strike_range": {"min": min(strikes), "max": max(strikes), "count": len(strikes)},
        "rows": rows,
        "spot_validation": analysis.get("spot_validation", {}),
        "metrics": analysis.get("metrics", {}),
        "option_totals": analysis.get("option_totals", {}),
        "levels": analysis.get("levels", {}),
        "data_quality": analysis.get("data_quality", {}),
        "provenance": {
            "provider": "Upstox",
            "method": "existing read-only option-chain GET + V3 spot validation",
            "http_method": "GET",
        },
    }
    return snapshot


def ensure_snapshot_indexes(collection: Any) -> None:
    collection.create_index("snapshot_hash", unique=True, name="uniq_snapshot_hash")
    collection.create_index(
        [("index", 1), ("expiry", 1), ("captured_at", -1)],
        name="snapshot_index_expiry_time",
    )


def archive_snapshot(collection: Any, snapshot: dict[str, Any]) -> str:
    """Insert only. Deliberately never update or upsert historical snapshots."""
    collection.insert_one(snapshot)
    return str(snapshot["_id"])


def compatible_snapshots(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Only compare identical index/expiry/strike coverage; missing OI/IV stays missing."""
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    return all(left.get(key) == right.get(key) for key in ("index", "expiry", "instrument_key", "strike_range"))
