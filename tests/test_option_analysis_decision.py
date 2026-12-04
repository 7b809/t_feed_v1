import unittest
from algoai.cli.option_decision import build_final_decision


def sample(pcr=1.25, change=0.4, ce="Short Buildup", pe="Short Buildup"):
    return {"read_only": True, "status": "ok", "index": "NIFTY", "expiry": "2026-12-10",
            "resolved_expiry": "2026-12-10", "metrics": {"pcr": pcr},
            "spot": {"ltp": 25000, "prev_close": 24900, "change_pct": change},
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
                    SimpleNamespace(env_file=".env", index="NIFTY", expiry="nearest"),
                    SimpleNamespace(name="option-analysis", access="read-only"),
                    Path("handler.py"), {}, {"type": "object"}, ["--index", "NIFTY"])
        rendered = output.getvalue()
        parsed = json.loads(rendered)
        self.assertEqual(code, 0)
        self.assertEqual(parsed["final_decision"]["decision"], "CALL_BIAS")
        self.assertEqual(parsed["market_data"]["complete_original_option_chain_json"], source)
        self.assertEqual(rendered.count("\n{"), 1)
        self.assertTrue(rendered.lstrip().startswith("{"))
        self.assertTrue(rendered.rstrip().endswith("}"))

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

    def test_missing_metrics(self):
        out = build_final_decision(sample(None, None, "Insufficient Data", "Insufficient Data"))
        self.assertEqual(out["final_decision"]["decision"], "NO_CLEAR_EDGE")


if __name__ == "__main__":
    unittest.main()
