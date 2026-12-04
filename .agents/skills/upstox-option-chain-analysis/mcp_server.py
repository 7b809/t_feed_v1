"""Read-only MCP bridge for the existing AlgoAI Upstox option-chain skill.

The bridge delegates all data access, authentication, expiry resolution, and
analysis to the existing AlgoAI skill. It does not call Upstox directly and
does not accept or expose credentials.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILL_NAME = "upstox-option-chain-analysis"
DEFAULT_ALGOAI_BIN = "/home/ubuntu/.local/bin/algoai"
DEFAULT_TIMEOUT_SECONDS = 90

SUPPORTED_INDICES = {
    "NIFTY": {
        "instrument_key": "NSE_INDEX|Nifty 50",
        "lot_size": 65,
        "strike_step": 50,
    },
    "BANKNIFTY": {
        "instrument_key": "NSE_INDEX|Nifty Bank",
        "lot_size": 30,
        "strike_step": 100,
    },
    "MIDCPNIFTY": {
        "instrument_key": "NSE_INDEX|NIFTY MID SELECT",
        "lot_size": 75,
        "strike_step": 25,
    },
    "SENSEX": {
        "instrument_key": "BSE_INDEX|SENSEX",
        "lot_size": 20,
        "strike_step": 100,
    },
}
SUPPORTED_EXPIRY_ALIASES = (
    "nearest",
    "current_week",
    "next_week",
    "far_week",
    "current_month",
    "next_month",
    "far_month",
)
EXPIRY_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

mcp = FastMCP(
    "upstox-option-chain-analysis",
    instructions=(
        "Read-only tools for retrieving and analyzing Upstox index option-chain "
        "snapshots through the existing AlgoAI skill. No order-placement or "
        "account-mutation tools are exposed. Treat analysis levels as observations, "
        "not guaranteed predictions or automatic trade instructions."
    ),
)


def _algoai_executable() -> str:
    configured = os.environ.get("ALGOAI_BIN", "").strip()
    candidate = configured or DEFAULT_ALGOAI_BIN
    resolved = shutil.which(candidate) if not Path(candidate).is_absolute() else candidate
    if not resolved or not Path(resolved).is_file():
        raise FileNotFoundError(
            "AlgoAI executable was not found. Set ALGOAI_BIN to the absolute "
            "path of the existing algoai launcher."
        )
    return resolved


def _validate_expiry(expiry: str) -> str:
    value = expiry.strip().lower()
    if value in SUPPORTED_EXPIRY_ALIASES:
        return value
    if EXPIRY_DATE_RE.fullmatch(value):
        # The underlying skill performs strict calendar-date validation.
        return value
    allowed = ", ".join(SUPPORTED_EXPIRY_ALIASES)
    raise ValueError(
        f"Unsupported expiry '{expiry}'. Use YYYY-MM-DD or one of: {allowed}."
    )


def _error_result(index: str, expiry: str, message: str) -> dict:
    return {
        "read_only": True,
        "status": "error",
        "index": index,
        "expiry": expiry,
        "error": message,
    }


def _run_analysis(index: str, expiry: str, window: int) -> dict:
    normalized_index = index.strip().upper()
    if normalized_index not in SUPPORTED_INDICES:
        return _error_result(index, expiry, "Unsupported index.")
    if not isinstance(window, int) or isinstance(window, bool) or not 1 <= window <= 50:
        return _error_result(normalized_index, expiry, "window must be an integer from 1 to 50.")

    try:
        normalized_expiry = _validate_expiry(expiry)
        executable = _algoai_executable()
    except (ValueError, FileNotFoundError) as exc:
        return _error_result(normalized_index, expiry, str(exc))

    script_args = [
        "--index",
        normalized_index,
        "--expiry",
        normalized_expiry,
        "--window",
        str(window),
    ]
    command = [
        executable,
        "run",
        SKILL_NAME,
        "--result-format",
        "json",
        "--script-args-json",
        json.dumps(script_args, separators=(",", ":")),
    ]

    try:
        completed = subprocess.run(
            command,
            cwd=str(REPO_ROOT),
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=DEFAULT_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _error_result(
            normalized_index,
            normalized_expiry,
            f"AlgoAI analysis exceeded the {DEFAULT_TIMEOUT_SECONDS}-second timeout.",
        )
    except OSError:
        return _error_result(
            normalized_index,
            normalized_expiry,
            "Could not start the AlgoAI launcher. Check ALGOAI_BIN and execute permissions.",
        )

    # The CLI's JSON result is the public contract. Never return raw stderr,
    # because subprocess diagnostics must not leak environment or credential data.
    try:
        result = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError):
        return _error_result(
            normalized_index,
            normalized_expiry,
            "AlgoAI did not return valid JSON. Check the launcher and skill installation logs.",
        )

    if not isinstance(result, dict):
        return _error_result(
            normalized_index,
            normalized_expiry,
            "AlgoAI returned an unexpected JSON structure.",
        )

    # Enforce the safety contract at the bridge boundary as well as in the skill.
    if result.get("read_only") is not True:
        return _error_result(
            normalized_index,
            normalized_expiry,
            "The analysis result did not affirm the read-only contract; response rejected.",
        )

    if completed.returncode != 0 and result.get("status") != "error":
        result["status"] = "error"
        result["error"] = "AlgoAI exited unsuccessfully; inspect server-side launcher logs."

    return result


@mcp.tool()
def analyze_option_chain(
    index: Literal["NIFTY", "BANKNIFTY", "MIDCPNIFTY", "SENSEX"] = "NIFTY",
    expiry: str = "current_week",
    window: int = 12,
) -> dict:
    """Fetch and analyze one live Upstox index option chain (read-only).

    Args:
        index: Supported index symbol.
        expiry: YYYY-MM-DD or nearest/current_week/next_week/far_week/
            current_month/next_month/far_month.
        window: Number of strike intervals on each side of ATM (1-50).
    """
    return _run_analysis(index, expiry, window)


@mcp.tool()
def get_supported_indices() -> dict:
    """List supported indices and their configured instrument/contract metadata.

    Lot size and strike step are informational metadata and may change.
    """
    return {
        "status": "ok",
        "read_only": True,
        "indices": SUPPORTED_INDICES,
        "note": (
            "Configured lot sizes and strike steps are informational. Verify "
            "current exchange contract specifications before position sizing."
        ),
    }


@mcp.tool()
def get_supported_expiries() -> dict:
    """List supported relative expiry aliases and explicit-date format."""
    return {
        "status": "ok",
        "read_only": True,
        "aliases": list(SUPPORTED_EXPIRY_ALIASES),
        "explicit_date_format": "YYYY-MM-DD",
    }


if __name__ == "__main__":
    # MCP stdio transport: stdout is reserved for protocol messages.
    mcp.run(transport="stdio")
