import json
import subprocess
import threading
from config import settings

_AGY_LOCK = threading.Lock()


def analyze_with_agy(snapshot: dict) -> dict:
    prompt = (
        "You are an intraday NIFTY options chain analyst. Analyze ONLY the JSON snapshot below. "
        "Return ONLY valid JSON (no markdown fences) with keys:\n"
        "- market_bias: 'BULLISH' | 'BEARISH' | 'RANGE'\n"
        "- support_level: number\n"
        "- resistance_level: number\n"
        "- oi_buildup_takeaway: short string\n"
        "- scenarios: array of {if_nifty_reaches, contract, current_ltp, projected_ltp_range, note}\n"
        "Keep figures aligned with baseline_scenarios and mention IV/Gamma/Theta caveats.\n\n"
        f"SNAPSHOT:\n{json.dumps(snapshot)}"
    )

    with _AGY_LOCK:
        proc = subprocess.run(
            ["agy", "-p", prompt],
            capture_output=True,
            text=True,
            timeout=settings.agy_timeout_seconds,
            check=False,
        )

    if proc.returncode != 0:
        return {
            "error": "agy_failed",
            "returncode": proc.returncode,
            "stderr": (proc.stderr or "").strip()[:500],
        }

    raw_out = (proc.stdout or "").strip()
    cleaned = raw_out
    if cleaned.startswith("```"):
        lines = [ln for ln in cleaned.splitlines() if not ln.strip().startswith("```")]
        cleaned = "\n".join(lines).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return {"raw_text": raw_out}
