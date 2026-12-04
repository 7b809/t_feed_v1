from __future__ import annotations

from datetime import datetime, timezone
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))

from snapshot_archive import build_snapshot, archive_snapshot, compatible_snapshots


class FakeCollection:
    def __init__(self):
        self.docs = []
    def insert_one(self, doc):
        self.docs.append(doc)


class SnapshotArchiveTests(unittest.TestCase):
    def setUp(self):
        self.analysis = {"spot_validation": {"status": "OK"}, "metrics": {"atm_iv": None}}
        self.rows = [{"strike": 25000, "ce_oi": None, "ce_iv": None, "pe_oi": 10, "pe_iv": 12.0}]

    def test_preserves_unavailable_oi_and_iv(self):
        snap = build_snapshot(index="NIFTY", instrument_key="NSE_INDEX|Nifty 50",
            expiry="2026-12-10", spot=25010.0, rows=self.rows, analysis=self.analysis,
            captured_at=datetime(2026, 12, 5, tzinfo=timezone.utc))
        self.assertIsNone(snap["rows"][0]["ce_oi"])
        self.assertIsNone(snap["rows"][0]["ce_iv"])
        self.assertIsNone(snap["metrics"]["atm_iv"])

    def test_snapshot_is_inserted_once_without_update_path(self):
        collection = FakeCollection()
        snap = build_snapshot(index="NIFTY", instrument_key="NSE_INDEX|Nifty 50",
            expiry="2026-12-10", spot=25010.0, rows=self.rows, analysis=self.analysis)
        archive_snapshot(collection, snap)
        self.assertEqual(len(collection.docs), 1)

    def test_compatibility_requires_same_expiry_and_range(self):
        base = {"index": "NIFTY", "expiry": "2026-12-10", "instrument_key": "NSE_INDEX|Nifty 50",
                "strike_range": {"min": 24900, "max": 25100, "count": 5}}
        self.assertTrue(compatible_snapshots(base, dict(base)))
        self.assertFalse(compatible_snapshots(base, {**base, "expiry": "2026-12-17"}))
        self.assertFalse(compatible_snapshots(base, {**base, "strike_range": {"min": 24800, "max": 25100, "count": 6}}))


if __name__ == "__main__":
    unittest.main()
