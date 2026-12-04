import unittest
from algoai.cli.option_decision import build_final_decision


def sample(pcr=1.25, change=0.4, ce="Short Buildup", pe="Short Buildup"):
    return {"read_only": True, "status": "ok", "index": "NIFTY", "expiry": "2026-12-10",
            "resolved_expiry": "2026-12-10", "metrics": {"pcr": pcr},
            "spot": {"ltp": 24900 * (1 + change / 100) if change is not None else None, "prev_close": 24900, "change_pct": change},
            "spot_validation": {
                "status": "OK", "validated": True,
                "sources": {"upstox_ltp_v3": {
                    "last_price": 24900 * (1 + change / 100) if change is not None else None,
                    "previous_close": 24900,
                }},
                "warnings": [],
            },
            "option_totals": {"call_oi_change": 1000, "put_oi_change": 2500,
                              "oi_change_coverage": {"call_rows": 3, "put_rows": 3, "total_rows": 3}},
            "buildup_summary": [{"ce_buildup": ce, "pe_buildup": pe} for _ in range(3)],
            "levels": {"support_strikes": [{"strike": 24900}], "resistance_strikes": [{"strike": 25100}]},
            "data_quality": {"warnings": []}}


class FinalDecisionTests(unittest.TestCase):
    def test_final_decision_runner_emits_one_json_document_only(self):
        import json
        from contextlib import redirect_stdout
        from io import StringIO
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from algoai.cli.runner import _emit_final_decision

        source = {
            "read_only": True, "status": "ok", "index": "NIFTY", "expiry": "2026-12-10",
            "resolved_expiry": "2026-12-10", "metrics": {"pcr": 1.3},
            "spot": {"ltp": 25000, "prev_close": 24900, "change_pct": 0.5},
            "spot_validation": {
                "status": "OK", "validated": True,
                "sources": {"upstox_ltp_v3": {"last_price": 25000, "previous_close": 24900}},
                "warnings": [],
            },
            "buildup_summary": [],
            "option_totals": {"call_oi_change": 10, "put_oi_change": 20},
            "levels": {"support_strikes": [], "resistance_strikes": []},
            "data_quality": {"warnings": []},
        }
        def fake_runner(*args, **kwargs):
            print(json.dumps(source))
            return 0
        output = StringIO()
        with patch("algoai.cli.runner.run_python_json", side_effect=fake_runner):
            with redirect_stdout(output):
                code = _emit_final_decision(
                    SimpleNamespace(name="option-analysis", access="read-only"),
                    SimpleNamespace(env_file=".env", index="NIFTY", expiry="nearest"),
                    Path("handler.py"), {}, {"type": "object"}, ["--index", "NIFTY"])
        rendered = output.getvalue()
        parsed = json.loads(rendered)
        self.assertEqual(code, 0)
        self.assertEqual(parsed["final_decision"]["decision"], "CALL_BIAS")
        self.assertEqual(parsed["market_data"]["complete_original_option_chain_json"], source)
        self.assertTrue(rendered.lstrip().startswith("{"))
        self.assertTrue(rendered.rstrip().endswith("}"))


    def test_spot_change_uses_ltp_and_previous_close_not_provider_percentage(self):
        src = sample(change=0.4)
        # Deliberately make the provider percentage disagree with the price inputs.
        src["spot"]["ltp"] = 25000
        src["spot_validation"]["sources"]["upstox_ltp_v3"]["last_price"] = 25000
        out = build_final_decision(src)["final_decision"]
        calc = next(item for item in out["calculations"] if item["indicator"] == "UNDERLYING_SESSION_CHANGE")
        expected = (25000 - 24900) / 24900 * 100
        self.assertAlmostEqual(calc["result_pct"], expected)
        self.assertEqual(calc["inputs"]["provider_change_pct"], 0.4)
        self.assertAlmostEqual(calc["provider_comparison"]["calculated_minus_provider_pct_points"], expected - 0.4)
        self.assertAlmostEqual(out["context"]["spot_change_pct"], expected)
        self.assertEqual(out["context"]["provider_spot_change_pct"], 0.4)

    def test_spot_change_missing_ltp_is_unavailable_and_not_scored(self):
        src = sample(); src["spot"]["ltp"] = None
        src["spot_validation"]["sources"]["upstox_ltp_v3"]["last_price"] = None
        out = build_final_decision(src)["final_decision"]
        calc = next(item for item in out["calculations"] if item["indicator"] == "UNDERLYING_SESSION_CHANGE")
        self.assertIsNone(calc["result_pct"])
        self.assertEqual(calc["signal"], "UNAVAILABLE")
        self.assertEqual(calc["score_contribution"], {"bullish": 0, "bearish": 0})
        self.assertIsNone(out["context"]["spot_change_pct"])

    def test_spot_change_missing_previous_close_is_unavailable_and_not_scored(self):
        src = sample(); src["spot"].pop("prev_close")
        src["spot_validation"]["sources"]["upstox_ltp_v3"]["previous_close"] = None
        out = build_final_decision(src)["final_decision"]
        calc = next(item for item in out["calculations"] if item["indicator"] == "UNDERLYING_SESSION_CHANGE")
        self.assertIsNone(calc["result_pct"])
        self.assertEqual(calc["signal"], "UNAVAILABLE")
        self.assertEqual(calc["score_contribution"], {"bullish": 0, "bearish": 0})

    def test_spot_change_rejects_zero_or_negative_previous_close(self):
        for previous_close in (0, -1):
            with self.subTest(previous_close=previous_close):
                src = sample(); src["spot"]["prev_close"] = previous_close
                src["spot_validation"]["sources"]["upstox_ltp_v3"]["previous_close"] = previous_close
                out = build_final_decision(src)["final_decision"]
                calc = next(item for item in out["calculations"] if item["indicator"] == "UNDERLYING_SESSION_CHANGE")
                self.assertIsNone(calc["result_pct"])
                self.assertEqual(calc["signal"], "UNAVAILABLE")
                self.assertEqual(calc["score_contribution"], {"bullish": 0, "bearish": 0})

    def test_spot_change_neutral_calculation_does_not_use_provider_direction(self):
        src = sample(change=-0.8)
        src["spot"]["ltp"] = 24900.0
        src["spot"]["prev_close"] = 24900.0
        src["spot_validation"]["sources"]["upstox_ltp_v3"]["last_price"] = 24900.0
        src["spot_validation"]["sources"]["upstox_ltp_v3"]["previous_close"] = 24900.0
        out = build_final_decision(src)["final_decision"]
        calc = next(item for item in out["calculations"] if item["indicator"] == "UNDERLYING_SESSION_CHANGE")
        self.assertEqual(calc["result_pct"], 0.0)
        self.assertEqual(calc["signal"], "NEUTRAL")
        self.assertEqual(calc["score_contribution"], {"bullish": 0, "bearish": 0})

    def test_bullish(self):
        src = sample(); out = build_final_decision(src)
        self.assertEqual(out["final_decision"]["decision"], "CALL_BIAS")
        self.assertIs(out["market_data"]["complete_original_option_chain_json"], src)

    def test_bearish(self):
        out = build_final_decision(sample(0.6, -0.5, "Long Buildup", "Long Buildup"))
        self.assertEqual(out["final_decision"]["decision"], "PUT_BIAS")

    def test_conflicting(self):
        out = build_final_decision(sample(1.3, -0.5, "Neutral / Flat", "Neutral / Flat"))
        self.assertEqual(out["final_decision"]["decision"], "NO_CLEAR_EDGE")

    def test_error_fails_closed(self):
        src = sample(); src["status"] = "error"
        out = build_final_decision(src)
        self.assertEqual(out["final_decision"]["decision"], "NO_CLEAR_EDGE")
        self.assertEqual(out["final_decision"]["underlying_direction"], "UNAVAILABLE")


    def test_unreliable_spot_validation_blocks_directional_decision(self):
        src = sample(ce="Short Covering", pe="Short Buildup")
        src["spot_validation"]["status"] = "WARNING"
        src["spot_validation"]["validated"] = False
        src["spot_validation"]["warnings"] = ["V3 LTP does not match option-chain spot."]
        out = build_final_decision(src)["final_decision"]
        self.assertEqual(out["decision"], "NO_CLEAR_EDGE")
        self.assertEqual(out["underlying_direction"], "UNAVAILABLE")
        self.assertEqual(out["suggested_option_side"], "NONE")
        self.assertIn("V3 LTP does not match option-chain spot.", out["risk_notes"])

    def test_missing_metrics(self):
        out = build_final_decision(sample(None, None, "Insufficient Data", "Insufficient Data"))
        self.assertEqual(out["final_decision"]["decision"], "NO_CLEAR_EDGE")


if __name__ == "__main__":
    unittest.main()
