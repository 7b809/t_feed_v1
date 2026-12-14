"""Offline tests for the index-option-instruments filtering rules."""
from datetime import date
import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "index-option-instruments" / "scripts" / "fetch_index_instruments.py"
SPEC = importlib.util.spec_from_file_location("fetch_index_instruments", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class IndexOptionInstrumentTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "instrument_key": "NSE_INDEX|Nifty 50",
            "trading_symbol": "NIFTY 50",
        }
        self.contracts = [
            {"instrument_key": "NSE_FO|PE", "trading_symbol": "NIFTY PE", "underlying_key": self.config["instrument_key"], "strike_price": 100, "instrument_type": "PE", "expiry": "2026-12-31"},
            {"instrument_key": "NSE_FO|CE", "trading_symbol": "NIFTY CE", "underlying_key": self.config["instrument_key"], "strike_price": 100, "instrument_type": "CE", "expiry": "2026-12-31"},
            {"instrument_key": "NSE_FO|OUT", "trading_symbol": "OUT", "underlying_key": self.config["instrument_key"], "strike_price": 151, "instrument_type": "CE", "expiry": "2026-12-31"},
            {"instrument_key": "NSE_FO|OTHER", "trading_symbol": "OTHER", "underlying_key": "OTHER", "strike_price": 100, "instrument_type": "CE", "expiry": "2026-12-31"},
            {"instrument_key": "NSE_FO|OLD", "trading_symbol": "OLD", "underlying_key": self.config["instrument_key"], "strike_price": 100, "instrument_type": "CE", "expiry": "2026-12-01"},
        ]

    def test_nearest_expiry_ignores_expired(self):
        self.assertEqual(
            MODULE.select_nearest_expiry(self.contracts, today=date(2026, 12, 14)),
            "2026-12-31",
        )

    def test_filter_inclusive_boundaries_and_call_before_put(self):
        result = MODULE.filter_contracts(
            self.contracts, self.config["instrument_key"], "2026-12-31", 50, 150
        )
        self.assertEqual(
            [item["instrument_key"] for item in result],
            ["NSE_FO|CE", "NSE_FO|PE"],
        )

    def test_output_has_only_requested_fields_and_underlying_last(self):
        result = MODULE.build_instrument_list(
            "NIFTY", self.config, 100, self.contracts, "nearest", 50,
            today=date(2026, 12, 14),
        )
        self.assertEqual(
            result,
            [
                {"instrument_key": "NSE_FO|CE", "trading_symbol": "NIFTY CE"},
                {"instrument_key": "NSE_FO|PE", "trading_symbol": "NIFTY PE"},
                {"instrument_key": "NSE_INDEX|Nifty 50", "trading_symbol": "NIFTY 50"},
            ],
        )
        self.assertTrue(all(set(item) == {"instrument_key", "trading_symbol"} for item in result))


if __name__ == "__main__":
    unittest.main()
