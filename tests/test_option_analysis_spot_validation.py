import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import requests

from algoai.cli.spot_validation import validate_spot_data


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class SpotValidationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
        self.instrument_key = "NSE_INDEX|Nifty 50"
        self.ltp_payload = {
            "status": "success",
            "data": {"NSE_INDEX:Nifty 50": {
                "last_price": 25000.0, "cp": 24900.0, "volume": 1000, "ltq": 10
            }},
        }

    def ohlc_payload(self, *, age_seconds=30, valid=True):
        low, high = (24980.0, 25010.0) if valid else (25005.0, 24995.0)
        return {
            "status": "success",
            "data": {"NSE_INDEX:Nifty 50": {
                "last_price": 25000.0,
                "live_ohlc": {
                    "open": 24990.0, "high": high, "low": low, "close": 25000.0,
                    "volume": 500, "ts": int((self.now - timedelta(seconds=age_seconds)).timestamp() * 1000),
                },
                "prev_ohlc": {
                    "open": 24980.0, "high": 24995.0, "low": 24970.0, "close": 24990.0,
                    "volume": 400, "ts": int((self.now - timedelta(minutes=1, seconds=30)).timestamp() * 1000),
                },
            }},
        }

    def run_validation(self, chain_ltp=25000.0, chain_close=24900.0, *, age=30, valid=True):
        responses = [FakeResponse(self.ltp_payload), FakeResponse(self.ohlc_payload(age_seconds=age, valid=valid))]
        with patch("algoai.cli.spot_validation.requests.get", side_effect=responses) as get:
            result = validate_spot_data(
                self.instrument_key, chain_ltp, {"prev_close": chain_close}, "test-token", now=self.now
            )
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args_list[1].kwargs["params"]["interval"], "I1")
        return result

    def test_valid_ltp_and_one_minute_ohlc(self):
        result = self.run_validation()
        self.assertEqual(result["status"], "OK")
        self.assertTrue(result["validated"])
        self.assertAlmostEqual(
            result["calculated"]["session_change_pct"],
            (100 / 24900) * 100,
            places=6,
        )
        self.assertTrue(all(value is True for value in result["checks"].values()))

    def test_option_chain_ltp_mismatch_blocks_validation(self):
        result = self.run_validation(chain_ltp=24900.0)
        self.assertEqual(result["status"], "WARNING")
        self.assertFalse(result["validated"])
        self.assertFalse(result["checks"]["chain_ltp_matches"])

    def test_missing_legacy_previous_close_does_not_override_v3_close(self):
        result = self.run_validation(chain_close=None)
        self.assertEqual(result["status"], "OK")
        self.assertTrue(result["validated"])
        self.assertIsNone(result["checks"]["chain_previous_close_matches"])

    def test_mismatched_legacy_previous_close_warns_but_v3_validation_passes(self):
        result = self.run_validation(chain_close=25000.0)
        self.assertEqual(result["status"], "OK")
        self.assertTrue(result["validated"])
        self.assertFalse(result["checks"]["chain_previous_close_matches"])
        self.assertAlmostEqual(
            result["calculated"]["session_change_pct"],
            (100 / 24900) * 100,
            places=6,
        )
        self.assertTrue(any("previous close differs" in warning for warning in result["warnings"]))

    def test_stale_one_minute_candle_blocks_validation(self):
        result = self.run_validation(age=240)
        self.assertEqual(result["status"], "WARNING")
        self.assertFalse(result["checks"]["candle_fresh"])

    def test_invalid_ohlc_bounds_block_validation(self):
        result = self.run_validation(valid=False)
        self.assertEqual(result["status"], "WARNING")
        self.assertFalse(result["checks"]["live_ohlc_valid"])

    def test_ltp_http_error_returns_unavailable_without_raising(self):
        with patch(
            "algoai.cli.spot_validation.requests.get",
            side_effect=requests.exceptions.HTTPError("403 forbidden"),
        ):
            result = validate_spot_data(
                self.instrument_key, 25000.0, {"prev_close": 24900.0}, "test-token", now=self.now
            )
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertFalse(result["validated"])
        self.assertTrue(any("LTP request failed" in warning for warning in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
