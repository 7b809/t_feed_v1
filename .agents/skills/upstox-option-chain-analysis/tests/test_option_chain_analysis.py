"""Offline unit tests for the Upstox option-chain analysis skill."""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT_PATH = SKILL_DIR / "scripts" / "fetch_option_chain_analysis.py"
SCHEMA_PATH = SKILL_DIR / "schemas" / "result.schema.json"

spec = importlib.util.spec_from_file_location("option_chain_analysis", SCRIPT_PATH)
assert spec and spec.loader
analysis = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analysis)


class FormatAndClassificationTests(unittest.TestCase):
    def test_format_indian_oi(self):
        self.assertEqual(analysis.format_indian_oi(12_500_000), "1.25 Cr")
        self.assertEqual(analysis.format_indian_oi(250_000), "2.50 L")
        self.assertEqual(analysis.format_indian_oi(-150_000), "-1.50 L")
        self.assertEqual(analysis.format_indian_oi(12_345), "12,345")

    def test_buildup_classification_all_regimes(self):
        cases = [
            ((100, -1), "Short Buildup"),
            ((100, 1), "Long Buildup"),
            ((-100, 1), "Short Covering"),
            ((-100, -1), "Long Unwinding"),
            ((0, 1), "Neutral / Flat"),
            ((100, 0), "Neutral / Flat"),
        ]
        for values, expected in cases:
            with self.subTest(values=values):
                self.assertEqual(analysis.classify_buildup(*values), expected)


class AnalysisTests(unittest.TestCase):
    @staticmethod
    def sample_rows():
        rows = []
        for strike in range(22_800, 23_201, 50):
            rows.append({
                "strike": float(strike),
                "ce_oi": 1000.0 + (strike - 22_800) * 2,
                "ce_oi_chg": 100.0 if strike == 23_100 else 10.0,
                "ce_ltp": 100.0,
                "ce_ltp_chg": -2.0,
                "ce_iv": 12.0,
                "ce_delta": 0.5,
                "pe_oi": 1200.0 + (23_200 - strike) * 2,
                "pe_oi_chg": 150.0 if strike == 23_100 else 15.0,
                "pe_ltp": 110.0,
                "pe_ltp_chg": 2.0,
                "pe_iv": 14.0,
                "pe_delta": -0.5,
            })
        return rows

    def test_analysis_returns_expected_levels_and_metrics(self):
        result = analysis.analyze_rows(
            "NIFTY", "2026-12-10", 23_112.0, self.sample_rows()
        )
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["read_only"])
        self.assertEqual(result["metrics"]["atm_strike"], 23_100)
        self.assertEqual(result["metrics"]["implied_straddle_points"], 210.0)
        self.assertIsNotNone(result["metrics"]["pcr"])
        self.assertTrue(result["levels"]["resistance_strikes"])
        self.assertTrue(result["levels"]["support_strikes"])
        self.assertTrue(result["buildup_summary"])
        self.assertIn("upside_breakout", result["triggers"])

    def test_atm_exact_half_step_rounds_up(self):
        result = analysis.analyze_rows("NIFTY", "nearest", 23_125.0, self.sample_rows())
        self.assertEqual(result["metrics"]["atm_strike"], 23_150)

    def test_invalid_spot_and_window_rejected(self):
        with self.assertRaises(ValueError):
            analysis.analyze_rows("NIFTY", "nearest", 0, self.sample_rows())
        with self.assertRaises(ValueError):
            analysis.analyze_rows("NIFTY", "nearest", 23_100, self.sample_rows(), window=0)

    def test_zero_pcr_is_not_treated_as_missing(self):
        result = analysis.analyze_rows(
            "NIFTY", "nearest", 23_100, self.sample_rows(), overall_pcr=0
        )
        self.assertIn("PCR 0.00", result["triggers"]["bias_summary"])

    def test_missing_pcr_is_not_fabricated_in_bias(self):
        no_call_oi_rows = [{
            "strike": 23_100.0,
            "ce_oi": 0.0,
            "ce_oi_chg": 0.0,
            "ce_ltp": 0.0,
            "ce_ltp_chg": 0.0,
            "pe_oi": 100.0,
            "pe_oi_chg": 0.0,
            "pe_ltp": 10.0,
            "pe_ltp_chg": 0.0,
        }]
        result = analysis.analyze_rows(
            "NIFTY", "nearest", 23_100, no_call_oi_rows, overall_pcr=None
        )
        self.assertIn("PCR unavailable", result["triggers"]["bias_summary"])

    def test_empty_rows_produce_empty_levels_and_missing_pcr(self):
        result = analysis.analyze_rows("NIFTY", "nearest", 23_100, [])
        self.assertEqual(result["levels"]["resistance_strikes"], [])
        self.assertEqual(result["levels"]["support_strikes"], [])
        self.assertIsNone(result["metrics"]["pcr"])

    def test_output_contains_schema_required_fields(self):
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        result = analysis.analyze_rows(
            "NIFTY", "nearest", 23_100, self.sample_rows()
        )
        for key in schema["required"]:
            self.assertIn(key, result)
        self.assertTrue(result["read_only"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
