import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from algoai.cli.auto_router import detect_option_chain_request
from algoai.cli.arguments import parse_args
from algoai.cli.runner import run_auto
from algoai.utils.skill_parser import SkillMeta


class OptionChainIntentTests(unittest.TestCase):
    def test_run_command_accepts_natural_language_as_positional_task(self):
        args = parse_args([\"run\", \"Analyse\", \"NIFTY\", \"option\", \"chain\"])
        self.assertEqual(args.skill_name, \"Analyse\")
        self.assertEqual(args.context, [\"NIFTY\", \"option\", \"chain\"])
        self.assertEqual(args.prompt, \"NIFTY option chain\")

    def test_natural_language_nifty_current_week(self):
        request = detect_option_chain_request(
            "Analyse NIFTY option chain for current week and give JSON"
        )
        self.assertEqual(request.index, "NIFTY")
        self.assertEqual(request.expiry, "current_week")
        self.assertEqual(request.window, 12)

    def test_banknifty_next_week_and_window(self):
        request = detect_option_chain_request(
            "Analyse Bank Nifty option chain next week, window 8"
        )
        self.assertEqual(request.index, "BANKNIFTY")
        self.assertEqual(request.expiry, "next_week")
        self.assertEqual(request.window, 8)

    def test_sensex_explicit_expiry(self):
        request = detect_option_chain_request(
            "SENSEX option-chain analysis for 2026-12-31"
        )
        self.assertEqual(request.index, "SENSEX")
        self.assertEqual(request.expiry, "2026-12-31")

    def test_not_an_option_chain_request(self):
        self.assertIsNone(detect_option_chain_request("Show my portfolio holdings"))

    def test_invalid_window_is_rejected(self):
        with self.assertRaises(ValueError):
            detect_option_chain_request("NIFTY option chain window 51")


class NativeOptionChainExecutionTests(unittest.TestCase):
    def test_executes_json_handler_then_passes_validated_data_to_agy(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp) / "upstox-option-chain-analysis"
            (skill_dir / "scripts").mkdir(parents=True)
            (skill_dir / "schemas").mkdir()
            (skill_dir / "scripts" / "handler.py").write_text("# test handler", encoding="utf-8")
            (skill_dir / "schemas" / "result.json").write_text("{}", encoding="utf-8")
            skill = SkillMeta(
                name="upstox-option-chain-analysis",
                description="Read-only option-chain analysis",
                category="Market Analysis",
                access="read-only",
                path=skill_dir / "SKILL.md",
                root=Path(tmp),
                execution="direct-python",
                script="scripts/handler.py",
                result_schema="schemas/result.json",
            )
            args = SimpleNamespace(
                result_format="text", script_args_json=None, env_file=".env",
                model=None, skip_permissions=False, output_format=None,
                elapsed_log=False, progress_interval=5, allow_write=False,
            )
            payload = {"read_only": True, "status": "ok", "index": "BANKNIFTY"}

            def fake_json_runner(*_args, **kwargs):
                print(json.dumps(payload))
                return 0

            with patch("algoai.cli.runner.run_python_json", side_effect=fake_json_runner) as execute:
                with patch("algoai.cli.runner.launch_agy_with_token", return_value=0) as launch:
                    code = run_auto(
                        "Analyse Bank Nifty option chain next week, window 8",
                        [skill],
                        args,
                    )

            self.assertEqual(code, 0)
            self.assertEqual(execute.call_args.kwargs["script_args"], [
                "--index", "BANKNIFTY", "--expiry", "next_week", "--window", "8"
            ])
            agent_prompt = launch.call_args.kwargs["prompt"]
            self.assertIn('"read_only": true', agent_prompt)
            self.assertIn("Do not execute another market-data request", agent_prompt)
            self.assertEqual(launch.call_args.kwargs["skill_name"], skill.name)


if __name__ == "__main__":
    unittest.main()
