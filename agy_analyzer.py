"""Invoke the configured Antigravity CLI with a compact market snapshot."""
import json
import subprocess
import threading

from config import settings
from core.logger import get_logger

_AGY_LOCK = threading.Lock()
logger = get_logger(__name__)


def analyze_with_agy(snapshot: dict) -> dict:
    prompt = (
        "You are an intraday NIFTY options chain analyst. Analyze ONLY the JSON snapshot below. "
        "Return ONLY valid JSON (no markdown fences) with keys:\n"
        "- market_bias: 'BULLISH' | 'BEARISH' | 'RANGE'\n"
        "- support_level: number or null\n"
        "- resistance_level: number or null\n"
        "- oi_buildup_takeaway: short string\n"
        "- scenarios: array of {if_nifty_reaches, contract, current_ltp, projected_ltp_range, note}\n"
        "Use baseline_scenarios as underlying-level scenarios. Do not invent option-premium projections "
        "when projected_ltp_range is null. Mention IV/Gamma/Theta caveats.\n\n"
        f"SNAPSHOT:\n{json.dumps(snapshot, ensure_ascii=False)}"
    )

    try:
        with _AGY_LOCK:
            process = subprocess.run(
                ["agy", "-p", prompt],
                capture_output=True,
                text=True,
                timeout=settings.agy_timeout_seconds,
                check=False,
            )
    except subprocess.TimeoutExpired:
        logger.error("Antigravity analysis timed out after %ss", settings.agy_timeout_seconds)
        return {"error": "agy_timeout", "timeout_seconds": settings.agy_timeout_seconds}
    except FileNotFoundError:
        logger.error("Antigravity CLI executable 'agy' was not found")
        return {"error": "agy_not_installed"}

    if process.returncode != 0:
        logger.error("Antigravity CLI failed with return code %s", process.returncode)
        return {
            "error": "agy_failed",
            "returncode": process.returncode,
            "stderr": (process.stderr or "").strip()[:500],
        }

    raw_output = (process.stdout or "").strip()
    cleaned = raw_output
    if cleaned.startswith("```"):
        cleaned = "\n".join(
            line for line in cleaned.splitlines()
            if not line.strip().startswith("```")
        ).strip()

    try:
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            raise ValueError("Expected a JSON object")
        return parsed
    except (json.JSONDecodeError, ValueError):
        logger.warning("Antigravity returned output that was not a JSON object")
        return {"raw_text": raw_output}
