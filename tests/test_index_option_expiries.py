"""Offline tests for index-option-expiries."""
from datetime import date
import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "index-option-expiries" / "scripts" / "list_index_option_expiries.py"
SPEC = importlib.util.spec_from_file_location("list_index_option_expiries", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class IndexOptionExpiryTests(unittest.TestCase):
    def test_returns_unique_future_dates_sorted_ascending(self):
        contracts = [
            {"expiry": "2026-12-24"},
            {"expiry": "2026-12-17"},
            {"expiry": "2026-12-24"},
            {"expiry": "2026-12-10"},
            {"expiry": "invalid"},
            {"expiry": None},
        ]
        self.assertEqual(
            MODULE.extract_expiry_dates(contracts, today=date(2026, 12, 15)),
            ["2026-12-17", "2026-12-24"],
        )

    def test_keeps_expiry_equal_to_today(self):
        self.assertEqual(
            MODULE.extract_expiry_dates(
                [{"expiry": "2026-12-15"}], today=date(2026, 12, 15)
            ),
            ["2026-12-15"],
        )

    def test_empty_contract_list_returns_empty_list(self):
        self.assertEqual(MODULE.extract_expiry_dates([], today=date(2026, 12, 15)), [])


if __name__ == "__main__":
    unittest.main()
