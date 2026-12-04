import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from algoai.cli.arguments import parse_args
from algoai.cli.runner import run_skill
from algoai.utils.skill_parser import SkillMeta, discover_skills, find_skill


class OptionAnalysisAliasTests(unittest.TestCase):
    def test_alias_is_loaded_from_skill_frontmatter_and_resolvable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            skill_dir = root / "upstox-option-chain-analysis"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                "---\n"
                "name: option-analysis\n"
                "aliases: upstox-option-chain-analysis\n"
                "description: Read-only option chain\n"
                "category: Market Analysis\n"
                "access: read-only\n"
                "---\nInstructions\n",
                encoding="utf-8",
            )
            skills = discover_skills([root])
            self.assertEqual(len(skills), 1)
            self.assertEqual(skills[0].name, "option-analysis")
            self.assertEqual(skills[0].aliases, ("upstox-option-chain-analysis",))
            self.assertIs(find_skill(skills, "option-analysis"), skills[0])
            self.assertIs(find_skill(skills, "upstox-option-chain-analysis"), skills[0])

    def test_named_command_parses_option_analysis_defaults_and_overrides(self):
        defaults = parse_args(["run", "option-analysis"])
        self.assertIsNone(defaults.index)
        self.assertIsNone(defaults.expiry)
        self.assertIsNone(defaults.window)

        custom = parse_args([
            "run", "option-analysis", "--index", "BANKNIFTY",
            "--expiry", "next_week", "--window", "10",
        ])
        self.assertEqual(custom.index, "BANKNIFTY")
        self.assertEqual(custom.expiry, "next_week")
        self.assertEqual(custom.window, 10)

    def test_named_alias_runs_existing_handler_then_agi_explanation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill_dir = root / "upstox-option-chain-analysis"
            (skill_dir / "scripts").mkdir(parents=True)
            (skill_dir / "schemas").mkdir()
            (skill_dir / "scripts" / "handler.py").write_text("# handler", encoding="utf-8")
            (skill_dir / "schemas" / "result.json").write_text("{}", encoding="utf-8")
            skill = SkillMeta(
                name="option-analysis",
                aliases=("upstox-option-chain-analysis",),
                description="Read-only option chain",
                category="Market Analysis",
                access="read-only",
                path=skill_dir / "SKILL.md",
                root=root,
                execution="direct-python",
                script="scripts/handler.py",
                result_schema="schemas/result.json",
                decision_schema="schemas/final_decision.schema.json",
            )
            args = parse_args([
                "run", "option-analysis", "--index", "BANKNIFTY",
                "--expiry", "next_week", "--window", "10",
            ])
            args.env_file = ".env"
            args.model = None
            args.skip_permissions = False
            args.output_format = None
            args.elapsed_log = False
            args.progress_interval = 5
            args.allow_write = False
            payload = '{"read_only": true, "status": "ok", "index": "BANKNIFTY"}'

            def fake_json_runner(*_args, **kwargs):
                print(payload)
                return 0

            with patch("algoai.cli.runner.run_python_json", side_effect=fake_json_runner) as execute:
                with patch("algoai.cli.runner.launch_agy_with_token", return_value=0) as launch:
                    code = run_skill(skill, "", args)

            self.assertEqual(code, 0)
            self.assertEqual(execute.call_args.kwargs["script_args"], [
                "--index", "BANKNIFTY", "--expiry", "next_week", "--window", "10"
            ])
            self.assertIn('"read_only": true', launch.call_args.kwargs["prompt"])
            self.assertIn("complete original JSON", launch.call_args.kwargs["prompt"])
            self.assertEqual(launch.call_args.kwargs["skill_name"], skill.name)

    def test_legacy_skill_name_still_uses_native_option_handler(self):
        skill = SkillMeta(
            name="option-analysis",
            aliases=("upstox-option-chain-analysis",),
            description="Read-only option chain",
            category="Market Analysis",
            access="read-only",
            path=Path("/not-used/SKILL.md"),
            root=Path("/not-used"),
            execution="direct-python",
            script="scripts/handler.py",
            result_schema="schemas/result.json",
        )
        args = parse_args(["run", "upstox-option-chain-analysis"])
        args.env_file = ".env"
        with patch("algoai.cli.runner._run_option_analysis", return_value=0) as run_native:
            code = run_skill(skill, "", args)
        self.assertEqual(code, 0)
        run_native.assert_called_once()

    def test_final_decision_flag_parses(self):
        args = parse_args(["run", "option-analysis", "--final-decision"])
        self.assertTrue(args.final_decision)

    def test_option_analysis_is_always_read_only(self):
        skill = SkillMeta(
            name="option-analysis",
            aliases=("upstox-option-chain-analysis",),
            description="Read-only option chain",
            category="Market Analysis",
            access="write-capable",
            path=Path("/not-used/SKILL.md"),
            root=Path("/not-used"),
        )
        args = parse_args(["run", "option-analysis"])
        with patch("builtins.print") as output:
            code = run_skill(skill, "", args)
        self.assertEqual(code, 2)
        self.assertTrue(any("read-only" in str(call).lower() for call in output.call_args_list))


if __name__ == "__main__":
    unittest.main()
