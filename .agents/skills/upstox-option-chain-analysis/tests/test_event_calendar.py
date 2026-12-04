from __future__ import annotations

import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))

from event_calendar import normalize_event, ingest_feed_payload


class DuplicateError(Exception):
    code = 11000


class FakeCollection:
    def __init__(self):
        self.docs = {}
    def insert_one(self, doc):
        if doc["event_id"] in self.docs:
            raise DuplicateError("duplicate key")
        self.docs[doc["event_id"]] = doc
    def create_index(self, *args, **kwargs):
        return None


class EventCalendarTests(unittest.TestCase):
    def setUp(self):
        self.event = {
            "title": "RBI Monetary Policy Decision",
            "scheduled_at": "2026-12-10T10:00:00+05:30",
            "source_timestamp": "2026-12-01T12:00:00+05:30",
            "source_url": "https://www.rbi.org.in/example",
            "category": "central_bank",
        }

    def test_requires_source_url_and_timestamps(self):
        with self.assertRaises(ValueError):
            normalize_event({**self.event, "source_url": ""}, feed_url="https://feed.example")

    def test_requires_timezone_aware_timestamps(self):
        with self.assertRaises(ValueError):
            normalize_event({**self.event, "source_timestamp": "2026-12-01T12:00:00"}, feed_url="https://feed.example")

    def test_deduplicates_same_title_and_session_date(self):
        collection = FakeCollection()
        payload = [self.event, {**self.event, "source_url": "https://another.example/event"}]
        result = ingest_feed_payload(payload, feed_url="https://feed.example", collection=collection)
        self.assertEqual(result, {"inserted": 1, "duplicates": 1, "rejected": 0})

    def test_missing_event_data_is_rejected(self):
        result = ingest_feed_payload([{"title": "missing"}], feed_url="https://feed.example", collection=FakeCollection())
        self.assertEqual(result["rejected"], 1)


if __name__ == "__main__":
    unittest.main()
