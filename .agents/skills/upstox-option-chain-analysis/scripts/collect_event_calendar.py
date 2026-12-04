#!/usr/bin/env python3
"""Collect explicitly configured JSON event calendars into MongoDB.

Set MARKET_EVENT_FEEDS_JSON to a JSON array of {name, url} objects.
Each endpoint must return JSON events with title, scheduled_at,
source_timestamp and source_url. Only HTTP GET is used.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import requests
from dotenv import load_dotenv
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[4]
SKILL = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SKILL / "services"))

from event_calendar import ensure_event_indexes, ingest_feed_payload

TIMEOUT_SECONDS = 15


def main() -> int:
    load_dotenv(dotenv_path=ROOT / ".env", override=False)
    mongo_url = os.getenv("MONGO_URL", "").strip()
    feeds_raw = os.getenv("MARKET_EVENT_FEEDS_JSON", "").strip()
    if not mongo_url:
        raise RuntimeError("MONGO_URL is required; no MongoDB connection string was found.")
    if not feeds_raw:
        raise RuntimeError("Set MARKET_EVENT_FEEDS_JSON to a JSON array of configured event-feed URLs.")
    feeds = json.loads(feeds_raw)
    if not isinstance(feeds, list) or not feeds:
        raise ValueError("MARKET_EVENT_FEEDS_JSON must be a non-empty JSON array.")

    database = os.getenv("MARKET_DATA_DATABASE", "REAL_TIME_TRADING_SIGNAL")
    collection_name = os.getenv("MARKET_EVENTS_COLLECTION", "market_events")
    client = MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
    try:
        collection = client[database][collection_name]
        collection.create_index("event_id", unique=True, name="uniq_event_id")
        collection.create_index([("scheduled_at", 1), ("category", 1)], name="event_schedule_category")
        totals = {"inserted": 0, "duplicates": 0, "rejected": 0, "feeds": 0}
        for feed in feeds:
            if not isinstance(feed, dict) or not isinstance(feed.get("url"), str):
                raise ValueError("Each configured feed must contain a url.")
            url = feed["url"]
            if not url.startswith("https://"):
                raise ValueError("Event feed URLs must use HTTPS.")
            response = requests.get(url, headers={"Accept": "application/json"}, timeout=TIMEOUT_SECONDS)
            response.raise_for_status()
            result = ingest_feed_payload(response.json(), feed_url=url, collection=collection)
            for key in ("inserted", "duplicates", "rejected"):
                totals[key] += result[key]
            totals["feeds"] += 1
        print(json.dumps({"status": "ok", "database": database, "collection": collection_name, **totals}, indent=2))
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        raise SystemExit(1)
