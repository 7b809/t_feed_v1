"""Unit tests for the Antigravity MCP bridge (no live Upstox requests)."""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch


SERVER_PATH = (
    Path(__file__).resolve().parents[1]
    / ".agents"
    / "skills"
    / "upstox-option-chain-analysis"
    / "mcp_server.py"
)
SPEC = importlib.util.spec_from_file_location("upstox_option_chain_mcp", SERVER_PATH)
SERVER = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(SERVER)


class UpstoxOptionChainMCPTests(unittest.TestCase):
    @patch.object(SERVER, "_algoai_executable", return_value="/usr/local/bin/algoai")
    @patch.object(SERVER.subprocess, "run")
    def test_successful_analysis_passes_arguments_and_read_only_json(self, run, _binary):
        expected = {"read_only": True, "status": "ok", "index": "NIFTY", "expiry": "2026-12-08"}
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps(expected)
        result = SERVER._run_analysis("nifty", "current_week", 12)

        self.assertEqual(result, expected)
        command = run.call_args.args[0]
        self.assertEqual(command[:5], [
            "/usr/local/bin/algoai",
            "run",
            "upstox-option-chain-analysis",
            "--result-format",
            "json",
        ])
        self.assertEqual(
            json.loads(command[-1]),
            ["--index", "NIFTY", "--expiry", "current_week", "--window", "12"],
        )
        self.assertNotIn("shell", run.call_args.kwargs)

    @patch.object(SERVER, "_algoai_executable")
    @patch.object(SERVER.subprocess, "run")
    def test_invalid_expiry_is_rejected_before_process_launch(self, run, binary):
        result = SERVER._run_analysis("NIFTY", "arbitrary-command", 12)
        self.assertEqual(result["status"], "error")
        run.assert_not_called()
        binary.assert_not_called()

    @patch.object(SERVER, "_algoai_executable", return_value="/usr/local/bin/algoai")
    @patch.object(SERVER.subprocess, "run")
    def test_non_read_only_result_is_rejected(self, run, _binary):
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps({"read_only": False, "status": "ok"})
        result = SERVER._run_analysis("NIFTY", "current_week", 12)
        self.assertEqual(result["status"], "error")
        self.assertTrue(result["read_only"])
        self.assertIn("read-only contract", result["error"])

    @patch.object(SERVER, "_algoai_executable", return_value="/usr/local/bin/algoai")
    @patch.object(SERVER.subprocess, "run")
    def test_raw_stderr_is_not_returned(self, run, _binary):
        run.return_value.returncode = 1
        run.return_value.stdout = "not-json"
        run.return_value.stderr = "sensitive diagnostic content"
        result = SERVER._run_analysis("NIFTY", "current_week", 12)
        self.assertEqual(result["status"], "error")
        self.assertNotIn("sensitive diagnostic content", json.dumps(result))

    def test_supported_metadata_is_read_only(self):
        self.assertEqual(set(SERVER.SUPPORTED_INDICES), {
            "NIFTY", "BANKNIFTY", "MIDCPNIFTY", "SENSEX"
        })
        self.assertIn("next_week", SERVER.SUPPORTED_EXPIRY_ALIASES)


if __name__ == "__main__":
    unittest.main()
