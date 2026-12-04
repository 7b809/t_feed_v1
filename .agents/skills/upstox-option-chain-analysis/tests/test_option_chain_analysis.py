"""Offline unit tests for the Upstox option-chain analysis skill."""

from __future__ import annotations

import importlib.util
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT_PATH = SKILL_DIR / "scripts" / "fetch_option_chain_analysis.py"
SCHEMA_PATH = SKILL_DIR / "schemas" / "result.schema.json"

spec = importlib.util.spec_from_file_location("option_chain_analysis", SCRIPT_PATH)
assert spec and spec.loader
analysis = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analysis)


def sample_rows():
    rows = []
    for strike in range(22_800, 23_401, 50):
        rows.append({
            "strike": float(strike),
            "ce_oi": 1000.0 + (strike - 22_800) * 2,
            "ce_oi_chg": 100.0 if strike == 23_100 else 10.0,
            "ce_ltp": 100.0, "ce_ltp_chg": -2.0,
            "ce_volume": 500, "ce_iv": 12.0, "ce_delta": 0.5,
            "ce_gamma": 0.001, "ce_theta": -2.0, "ce_vega": 3.0,
            "pe_oi": 1200.0 + (23_400 - strike) * 2,
            "pe_oi_chg": 150.0 if strike == 23_100 else 15.0,
            "pe_ltp": 110.0, "pe_ltp_chg": 2.0,
            "pe_volume": 700, "pe_iv": 14.0, "pe_delta": -0.5,
            "pe_gamma": 0.001, "pe_theta": -2.0, "pe_vega": 3.0,
        })
    return rows


def raw_chain_item(strike=23100):
    return {
        "expiry": "2026-12-10",
        "strike_price": strike,
        "underlying_spot_price": 23112.0,
        "call_options": {
            "instrument_key": "NSE_FO|123",
            "market_data": {"ltp": 100, "close_price": 98, "oi": 1200, "prev_oi": 1000, "volume": 10000},
            "option_greeks": {"iv": 12.5, "delta": 0.5, "gamma": 0.001, "theta": -2, "vega": 3},
        },
        "put_options": {
            "instrument_key": "NSE_FO|124",
            "market_data": {"ltp": 110, "close_price": 112, "oi": 1500, "prev_oi": 1400, "volume": 12000},
            "option_greeks": {"iv": 14.5, "delta": -0.5, "gamma": 0.001, "theta": -2, "vega": 3},
        },
    }


class TokenResolutionTests(unittest.TestCase):
    def test_environment_token_takes_precedence_without_database_lookup(self):
        with patch.dict(os.environ, {"UPSTOX_ACCESS_TOKEN": "env-token"}):
            with patch("algoai.core.token_manager.load_access_token") as loader:
                self.assertEqual(analysis.resolve_token(), "env-token")
                loader.assert_not_called()

    def test_direct_python_uses_shared_mongodb_token_manager(self):
        with patch.dict(os.environ, {"UPSTOX_ACCESS_TOKEN": ""}):
            with patch(
                "algoai.core.token_manager.load_access_token",
                return_value="mongodb-token",
            ) as loader:
                self.assertEqual(analysis.resolve_token(), "mongodb-token")
                loader.assert_called_once_with(analysis.REPO_ROOT / ".env")

    def test_database_lookup_failure_is_reported_without_secret_details(self):
        with patch.dict(os.environ, {"UPSTOX_ACCESS_TOKEN": ""}):
            with patch(
                "algoai.core.token_manager.load_access_token",
                side_effect=RuntimeError("sensitive mongo connection detail"),
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "MongoDB-backed Upstox token lookup failed"
                ) as raised:
                    analysis.resolve_token()
                self.assertNotIn("sensitive mongo connection detail", str(raised.exception))


class FormattingAndClassificationTests(unittest.TestCase):
    def test_format_indian_oi(self):
        self.assertEqual(analysis.format_indian_oi(12_500_000), "1.25 Cr")
        self.assertEqual(analysis.format_indian_oi(250_000), "2.50 L")
        self.assertEqual(analysis.format_indian_oi(-150_000), "-1.50 L")
        self.assertEqual(analysis.format_indian_oi(12_345), "12,345")
        self.assertIsNone(analysis.format_indian_oi(None))

    def test_buildup_classification(self):
        cases = [
            ((100, -1), "Short Buildup"), ((100, 1), "Long Buildup"),
            ((-100, 1), "Short Covering"), ((-100, -1), "Long Unwinding"),
            ((0, 1), "Neutral / Flat"), ((100, 0), "Neutral / Flat"),
            ((None, 2), "Insufficient Data"), ((10, None), "Insufficient Data"),
        ]
        for values, expected in cases:
            with self.subTest(values=values):
                self.assertEqual(analysis.classify_buildup(*values), expected)

    def test_expiry_keyword_and_validation(self):
        instrument_key = "NSE_INDEX|Nifty 50"
        token = "test-token"

        # When the contracts endpoint is unavailable, supported relative
        # aliases are passed through for the option-chain endpoint to resolve.
        with patch.object(
            analysis,
            "fetch_live_expiries",
            side_effect=RuntimeError("Contracts API unavailable"),
        ):
            for expiry in ("nearest", "next_week", "current_month"):
                with self.subTest(expiry=expiry):
                    resolved, live_expiries = analysis.resolve_expiry(
                        expiry, instrument_key, token
                    )
                    self.assertEqual(resolved, expiry)
                    self.assertEqual(live_expiries, [])

            resolved, live_expiries = analysis.resolve_expiry(
                "2026-12-10", instrument_key, token
            )
            self.assertEqual(resolved, "2026-12-10")
            self.assertEqual(live_expiries, [])

            with self.assertRaises(ValueError):
                analysis.resolve_expiry(
                    "next Tuesday", instrument_key, token
                )


class ChainNormalizationTests(unittest.TestCase):
    def test_normalizes_upstox_chain_shape_and_changes(self):
        spot, expiry, rows, warnings = analysis.normalize_chain_rows([raw_chain_item()])
        self.assertEqual(spot, 23112)
        self.assertEqual(expiry, "2026-12-10")
        self.assertEqual(rows[0]["ce_oi_chg"], 200)
        self.assertEqual(rows[0]["pe_oi_chg"], 100)
        self.assertEqual(rows[0]["ce_ltp_chg"], 2)
        self.assertEqual(rows[0]["pe_ltp_chg"], -2)
        self.assertEqual(warnings, [])

    def test_missing_prev_oi_and_close_are_not_fabricated_as_zero(self):
        item = raw_chain_item()
        del item["call_options"]["market_data"]["prev_oi"]
        del item["put_options"]["market_data"]["close_price"]
        _, _, rows, warnings = analysis.normalize_chain_rows([item])
        self.assertIsNone(rows[0]["ce_oi_chg"])
        self.assertIsNone(rows[0]["pe_ltp_chg"])
        self.assertIn("ce_buildup", rows[0])
        self.assertEqual(rows[0]["ce_buildup"], "Insufficient Data")

    def test_malformed_strikes_are_skipped_and_reported(self):
        spot, _, rows, warnings = analysis.normalize_chain_rows([{}, raw_chain_item()])
        self.assertEqual(len(rows), 1)
        self.assertEqual(spot, 23112)
        self.assertTrue(warnings)


class AnalysisTests(unittest.TestCase):
    def test_aggregate_metrics_use_full_chain_and_return_report_sections(self):
        rows = sample_rows()
        result = analysis.analyze_rows("NIFTY", "2026-12-10", 23112, rows)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["read_only"])
        self.assertEqual(result["metrics"]["atm_strike"], 23100)
        self.assertEqual(result["metrics"]["implied_straddle_points"], 210)
        self.assertAlmostEqual(
            result["metrics"]["pcr"],
            sum(r["pe_oi"] for r in rows) / sum(r["ce_oi"] for r in rows),
            places=3,
        )
        self.assertEqual(result["option_totals"]["call_volume"], 500 * len(rows))
        self.assertTrue(result["levels"]["resistance_strikes"])
        self.assertTrue(result["levels"]["support_strikes"])
        self.assertTrue(result["buildup_summary"])
        self.assertIn("atm_call", result["greeks"])
        self.assertIn("direction", result["market_bias"])
        self.assertIn("warnings", result["data_quality"])

    def test_heavy_oi_addition_notes_distinguish_writing_and_buying(self):
        cases = [
            ("ce", -1.0, "Heavy fresh Call writing", "potential resistance"),
            ("ce", 1.0, "Heavy fresh Call buying", "bullish option-premium participation"),
            ("pe", -1.0, "Heavy fresh Put writing", "potential support"),
            ("pe", 1.0, "Heavy fresh Put buying", "bearish option-premium participation"),
        ]
        for side, premium_change, expected_action, expected_interpretation in cases:
            with self.subTest(side=side, premium_change=premium_change):
                rows = sample_rows()
                atm = next(row for row in rows if row["strike"] == 23100)
                oi_key = f"{side}_oi"
                change_key = f"{side}_oi_chg"
                premium_key = f"{side}_ltp_chg"
                atm[change_key] = atm[oi_key] * 0.50
                atm[premium_key] = premium_change

                other_side = "pe" if side == "ce" else "ce"
                atm[f"{other_side}_oi_chg"] = 0.0

                result = analysis.analyze_rows("NIFTY", "nearest", 23112, rows)
                notes = result["triggers"]["squeeze_notes"]
                self.assertEqual(len(notes), 1)
                self.assertIn(expected_action, notes[0])
                self.assertIn(expected_interpretation, notes[0])

    def test_half_step_rounds_up(self):
        result = analysis.analyze_rows("NIFTY", "nearest", 23125, sample_rows())
        self.assertEqual(result["metrics"]["atm_strike"], 23150)

    def test_nearest_actual_strike_used_when_grid_strike_missing(self):
        rows = [row for row in sample_rows() if row["strike"] != 23100]
        result = analysis.analyze_rows("NIFTY", "nearest", 23112, rows)
        self.assertEqual(result["metrics"]["atm_strike"], 23050)

    def test_missing_previous_data_is_not_classified_as_flat(self):
        rows = sample_rows()
        rows[0]["ce_oi_chg"] = None
        rows[0]["ce_ltp_chg"] = None
        result = analysis.analyze_rows("NIFTY", "nearest", 23112, rows)
        self.assertIn("Some prev_oi values are missing", " ".join(result["data_quality"]["warnings"]))

    def test_zero_pcr_is_not_treated_as_missing(self):
        result = analysis.analyze_rows("NIFTY", "nearest", 23100, sample_rows(), overall_pcr=0)
        self.assertIn("PCR 0.00", result["market_bias"]["summary"])

    def test_zero_call_oi_makes_pcr_unavailable(self):
        rows = [{"strike": 23100, "ce_oi": 0, "pe_oi": 100, "ce_ltp": 1, "pe_ltp": 2}]
        result = analysis.analyze_rows("NIFTY", "nearest", 23100, rows)
        self.assertIsNone(result["metrics"]["pcr"])

    def test_missing_atm_side_makes_straddle_unavailable(self):
        rows = sample_rows()
        atm = next(row for row in rows if row["strike"] == 23100)
        atm["pe_ltp"] = None
        result = analysis.analyze_rows("NIFTY", "nearest", 23112, rows)
        self.assertIsNone(result["metrics"]["implied_straddle_points"])
        self.assertTrue(any("ATM straddle unavailable" in w for w in result["data_quality"]["warnings"]))

    def test_empty_rows_and_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            analysis.analyze_rows("NIFTY", "nearest", 23100, [])
        with self.assertRaises(ValueError):
            analysis.analyze_rows("NIFTY", "nearest", 0, sample_rows())
        with self.assertRaises(ValueError):
            analysis.analyze_rows("NIFTY", "nearest", 23100, sample_rows(), window=0)

    def test_error_1010_is_terminal_and_actionable(self):
        import requests

        error_payload = {
            "error_code": 1010,
            "error_name": "browser_signature_banned",
            "ray_id": "ray-test",
            "timestamp": "2026-12-04T05:35:25Z",
        }
        response = requests.Response()
        response.status_code = 403
        response.url = "https://api.upstox.com/v2/option/chain"
        response._content = json.dumps(error_payload).encode("utf-8")
        response.headers["Content-Type"] = "application/json"

        # All HTTP traffic in this skill uses the requests package.
        with patch.object(
            analysis.requests, "get", return_value=response
        ) as mock_get:
            with self.assertRaisesRegex(
                RuntimeError, "UPSTOX_ACCESS_BLOCKED"
            ):
                analysis._upstox_get(
                    "https://api.upstox.com/v2/option/chain",
                    {},
                    "not-a-real-token",
                )

        mock_get.assert_called_once()

    def test_output_has_schema_required_fields(self):
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        result = analysis.analyze_rows("NIFTY", "nearest", 23112, sample_rows())
        for key in schema["required"]:
            self.assertIn(key, result)
        self.assertTrue(result["read_only"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

