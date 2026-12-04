#!/usr/bin/env python3
"""Fetch and immutably archive one Upstox index option-chain snapshot."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[4]
SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SKILL / "services"))
sys.path.insert(0, str(SCRIPTS))

from snapshot_archive import archive_snapshot, build_snapshot, ensure_snapshot_indexes
from fetch_option_chain_analysis import INDEX_CONFIG, analyze_rows, fetch_live_upstox_chain, resolve_token


def main() -> int:
    parser = argparse.ArgumentParser(description="Archive one read-only Upstox option-chain snapshot.")
    parser.add_argument("--index", default="NIFTY", choices=sorted(INDEX_CONFIG))
    parser.add_argument("--expiry", default="nearest")
    args = parser.parse_args()

    mongo_url = os.getenv("MONGO_URL", "").strip()
    if not mongo_url:
        raise RuntimeError("MONGO_URL is required.")
    token = resolve_token()
    spot, resolved_expiry, rows, session = fetch_live_upstox_chain(args.index, args.expiry, token)
    # Reuse the exact normalized chain and validated session metadata; this is
    # local deterministic calculation and does not change decision scoring.
    analysis = analyze_rows(args.index, resolved_expiry, spot, rows, session_meta=session)
    snapshot = build_snapshot(
        index=args.index,
        instrument_key=INDEX_CONFIG[args.index]["instrument_key"],
        expiry=resolved_expiry,
        spot=spot,
        rows=rows,
        analysis=analysis,
    )
    database = os.getenv("MARKET_DATA_DATABASE", "REAL_TIME_TRADING_SIGNAL")
    collection_name = os.getenv("MARKET_SNAPSHOTS_COLLECTION", "market_option_chain_snapshots")
    client = MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
    try:
        collection = client[database][collection_name]
        ensure_snapshot_indexes(collection)
        snapshot_id = archive_snapshot(collection, snapshot)
        print(json.dumps({
            "status": "ok",
            "read_only": True,
            "snapshot_id": snapshot_id,
            "index": args.index,
            "expiry": resolved_expiry,
            "captured_at": snapshot["captured_at"],
            "strike_count": len(rows),
            "spot_validation": snapshot["spot_validation"].get("status", "UNAVAILABLE"),
            "database": database,
            "collection": collection_name,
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
