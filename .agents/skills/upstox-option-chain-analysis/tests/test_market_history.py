from __future__ import annotations
from datetime import datetime, timezone
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
from market_history import event_radar, snapshots_near_event

class FakeCursor:
    def __init__(self, items):
        self.items = list(items)
    def limit(self, count):
        self.items = self.items[:count]
        return self
    def sort(self, key, direction):
        self.items.sort(key=lambda item: item.get(key, ""), reverse=direction < 0)
        return self
    def skip(self, count):
        self.items = self.items[count:]
        return self
    def __iter__(self):
        return iter(self.items)

class FakeCollection:
    def __init__(self, docs):
        self.docs = docs
    def find(self, query):
        return FakeCursor(self.docs)

class MarketHistoryTests(unittest.TestCase):
    def test_event_radar_separates_past_live_and_future(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        collection = FakeCollection([
            {"event_id": "past", "scheduled_at": "2026-12-05T09:00:00+00:00", "status": "occurred", "affected_indices": ["NIFTY"]},
            {"event_id": "live", "scheduled_at": "2026-12-05T10:05:00+00:00", "status": "scheduled", "affected_indices": ["NIFTY"]},
            {"event_id": "future", "scheduled_at": "2026-12-05T12:00:00+00:00", "status": "scheduled", "affected_indices": ["NIFTY"]},
            {"event_id": "other", "scheduled_at": "2026-12-05T10:05:00+00:00", "status": "scheduled", "affected_indices": ["BANKNIFTY"]},
        ])
        result = event_radar(collection, index="NIFTY", window_hours=24, now=now)
        self.assertEqual([x["event_id"] for x in result["past"]], ["past"])
        self.assertEqual([x["event_id"] for x in result["live"]], ["live"])
        self.assertEqual([x["event_id"] for x in result["future"]], ["future"])

    def test_event_context_filters_snapshots_to_event_window(self):
        collection = FakeCollection([
            {"captured_at": "2026-12-05T11:00:00+00:00", "index": "NIFTY"},
            {"captured_at": "2026-12-08T11:00:00+00:00", "index": "NIFTY"},
            {"captured_at": "2026-12-04T11:00:00+00:00", "index": "NIFTY"},
        ])
        result = snapshots_near_event(collection, "NIFTY", "2026-12-05T10:00:00+00:00", hours=24)
        self.assertEqual(len(result), 2)

if __name__ == "__main__":
    unittest.main()
