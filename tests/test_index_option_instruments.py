"""Offline tests for index-option-instruments filtering and enrichment."""
from datetime import date, datetime
import importlib.util
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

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


    def test_latest_intraday_candle_uses_newest_timestamp_not_array_position(self):
        candles = [
            ["2026-12-14T15:38:00+05:30", 25885.85, 25885.85, 25885.85, 25885.85, 0, 0],
            ["2026-12-14T15:37:00+05:30", 25880.00, 25880.00, 25880.00, 25880.00, 0, 0],
            ["2026-12-14T15:36:00+05:30", 25870.00, 25870.00, 25870.00, 25870.00, 0, 0],
        ]
        timestamp, close = MODULE.select_latest_intraday_candle(candles)
        self.assertEqual(timestamp, "2026-12-14T15:38:00+05:30")
        self.assertEqual(close, 25885.85)

    def test_latest_intraday_candle_ignores_invalid_rows(self):
        candles = [
            ["invalid-timestamp", 1, 1, 1, 1, 0, 0],
            ["2026-12-14T15:37:00+05:30", 10, 10, 10, 10, 0, 0],
        ]
        timestamp, close = MODULE.select_latest_intraday_candle(candles)
        self.assertEqual(timestamp, "2026-12-14T15:37:00+05:30")
        self.assertEqual(close, 10.0)

    def test_market_quote_ohlc_is_primary_and_history_is_fallback(self):
        original_fetch = MODULE.fetch_latest_ohlc_candle
        original_import = __import__
        class FakeConfiguration:
            access_token = None
        class FakeApiClient:
            def __init__(self, configuration):
                pass
        class FakeHistoryApi:
            def __init__(self, client):
                pass
            def get_intra_day_candle_data(self, instrument_key, unit, interval):
                return {"data": {"candles": [
                    ["2026-12-14T15:39:00+05:30", 101, 102, 100, 101.5, 0, 0]
                ]}}
        class FakeSDK:
            Configuration = FakeConfiguration
            ApiClient = FakeApiClient
            HistoryV3Api = FakeHistoryApi
        try:
            MODULE.fetch_latest_ohlc_candle = lambda key, token: (
                "2026-12-14T15:40:00+05:30", 102.5
            )
            timestamp, close, source = MODULE.fetch_latest_intraday_candle(
                self.config["instrument_key"], "test-token"
            )
            self.assertEqual(timestamp, "2026-12-14T15:40:00+05:30")
            self.assertEqual(close, 102.5)
            self.assertEqual(source, "upstox_v3_market_quote_ohlc_I1")
        finally:
            MODULE.fetch_latest_ohlc_candle = original_fetch

    def test_history_intraday_is_used_when_primary_ohlc_fails(self):
        original_fetch = MODULE.fetch_latest_ohlc_candle
        original_module = __import__("sys").modules.get("upstox_client")
        class FakeConfiguration:
            access_token = None
        class FakeApiClient:
            def __init__(self, configuration):
                pass
        class FakeHistoryApi:
            def __init__(self, client):
                pass
            def get_intra_day_candle_data(self, instrument_key, unit, interval):
                return {"data": {"candles": [
                    ["2026-12-14T15:39:00+05:30", 101, 102, 100, 101.5, 0, 0]
                ]}}
        class FakeSDK:
            Configuration = FakeConfiguration
            ApiClient = FakeApiClient
            HistoryV3Api = FakeHistoryApi
        import sys
        try:
            MODULE.fetch_latest_ohlc_candle = lambda key, token: (_ for _ in ()).throw(
                RuntimeError("OHLC unavailable")
            )
            sys.modules["upstox_client"] = FakeSDK
            timestamp, close, source = MODULE.fetch_latest_intraday_candle(
                self.config["instrument_key"], "test-token"
            )
            self.assertEqual(timestamp, "2026-12-14T15:39:00+05:30")
            self.assertEqual(close, 101.5)
            self.assertEqual(source, "upstox_v3_intraday_1m_close")
        finally:
            MODULE.fetch_latest_ohlc_candle = original_fetch
            if original_module is None:
                sys.modules.pop("upstox_client", None)
            else:
                sys.modules["upstox_client"] = original_module

    def test_market_quote_ohlc_fallback_selects_newest_live_or_previous_minute(self):
        ts_previous = int(datetime(2026, 12, 14, 15, 37, tzinfo=ZoneInfo("Asia/Kolkata")).timestamp() * 1000)
        ts_live = int(datetime(2026, 12, 14, 15, 38, tzinfo=ZoneInfo("Asia/Kolkata")).timestamp() * 1000)
        data = {
            "NSE_INDEX:Nifty 50": {
                "live_ohlc": {"open": 101, "high": 103, "low": 100, "close": 102.5, "ts": ts_live},
                "prev_ohlc": {"open": 100, "high": 102, "low": 99, "close": 101.5, "ts": ts_previous},
            }
        }
        timestamp, close = MODULE.select_latest_market_quote_ohlc(
            data, self.config["instrument_key"]
        )
        self.assertEqual(timestamp, "2026-12-14T15:38:00+05:30")
        self.assertEqual(close, 102.5)

    def test_market_quote_ohlc_fallback_uses_previous_minute_when_live_missing(self):
        ts_previous = int(datetime(2026, 12, 14, 15, 37, tzinfo=ZoneInfo("Asia/Kolkata")).timestamp() * 1000)
        data = {
            "NSE_INDEX:Nifty 50": {
                "live_ohlc": None,
                "prev_ohlc": {"close": 101.5, "ts": ts_previous},
            }
        }
        timestamp, close = MODULE.select_latest_market_quote_ohlc(
            data, self.config["instrument_key"]
        )
        self.assertEqual(timestamp, "2026-12-14T15:37:00+05:30")
        self.assertEqual(close, 101.5)

    def test_market_quote_ohlc_fallback_rejects_missing_candle(self):
        with self.assertRaises(ValueError):
            MODULE.select_latest_market_quote_ohlc(
                {"NSE_INDEX:Nifty 50": {"live_ohlc": None, "prev_ohlc": None}},
                self.config["instrument_key"],
            )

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

    def test_build_response_includes_metadata_quotes_greeks_and_index_ohlc(self):
        options = MODULE.filter_contracts(
            self.contracts, self.config["instrument_key"], "2026-12-31", 50, 150
        )
        quotes = {
            "NSE_FO|CE": {"last_price": 10.5, "oi": 1000, "volume": 2000, "prev_close_price": 9.5},
            "NSE_FO|PE": {"last_price": 11.5, "oi": 1100, "volume": 2100, "prev_close_price": 10.5},
            self.config["instrument_key"]: {
                "last_price": 101, "prev_close_price": 100, "volume": 5000,
                "ohlc": {"open": 99, "high": 102, "low": 98, "close": 101},
            },
        }
        greeks = {
            "NSE_FO|CE": {"delta": 0.5, "gamma": 0.01, "theta": -2, "vega": 3, "iv": 0.2},
            "NSE_FO|PE": {"delta": -0.5, "gamma": 0.01, "theta": -2, "vega": 3, "iv": 0.21},
        }
        generated = datetime(2026, 12, 14, 11, 25, tzinfo=ZoneInfo("Asia/Kolkata"))
        result = MODULE.build_response(
            "NIFTY", self.config, 100, "2026-12-31", 50, options,
            quotes, greeks, generated_at=generated,
            spot_candle_timestamp="2026-12-14T15:38:00+05:30",
            spot_source="upstox_v3_market_quote_ohlc_I1",
        )
        self.assertEqual(set(result), {"metadata", "instruments", "data_quality"})
        self.assertEqual(result["metadata"]["total_instruments"], 3)
        self.assertEqual(result["metadata"]["spot_source"], "upstox_v3_market_quote_ohlc_I1")
        self.assertEqual(result["metadata"]["start_time"], "2026-12-14T09:15:00+05:30")
        self.assertEqual(result["metadata"]["end_time"], "2026-12-14T15:38:00+05:30")
        self.assertEqual(result["metadata"]["generated_at"], "2026-12-14T11:25:00+05:30")
        self.assertEqual(result["instruments"][0]["greeks"]["delta"], 0.5)
        self.assertEqual(result["instruments"][-1]["instrument_type"], "INDEX")
        self.assertEqual(result["instruments"][-1]["ohlc"]["high"], 102)
        self.assertEqual(result["instruments"][-1]["percent_change"], 1.0)
        self.assertEqual(result["data_quality"]["status"], "complete")

    def test_partial_market_data_keeps_identifiers_and_nulls_missing_values(self):
        options = MODULE.filter_contracts(
            self.contracts, self.config["instrument_key"], "2026-12-31", 50, 150
        )
        result = MODULE.build_response(
            "NIFTY", self.config, 100, "2026-12-31", 50, options,
            {}, {}, ["quotes batch 1: unavailable"], ["Greeks batch 1: unavailable"],
            spot_candle_timestamp="2026-12-14T15:38:00+05:30",
        )
        self.assertEqual(len(result["instruments"]), 3)
        self.assertEqual(result["instruments"][0]["instrument_key"], "NSE_FO|CE")
        self.assertIsNone(result["instruments"][0]["ltp"])
        self.assertIsNone(result["instruments"][0]["greeks"]["delta"])
        self.assertEqual(result["data_quality"]["status"], "partial")
        self.assertEqual(result["data_quality"]["quote_failed_batches"], 1)
        self.assertEqual(result["data_quality"]["greeks_failed_batches"], 1)

    def test_provider_key_normalization(self):
        data = {"NSE_FO:NIFTYCE": {"instrument_token": "NSE_FO|123", "last_price": 1}}
        self.assertEqual(MODULE._find_quote(data, "NSE_FO|123")["last_price"], 1)


if __name__ == "__main__":
    unittest.main()
