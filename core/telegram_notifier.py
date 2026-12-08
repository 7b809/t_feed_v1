from __future__ import annotations

import json
import logging
import os
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
logger = logging.getLogger("signal_analysis.telegram")


def _load_dotenv() -> None:
    """Load simple KEY=VALUE entries without overriding process environment."""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.is_file():
        return
    try:
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        return


def is_enabled() -> bool:
    _load_dotenv()
    enabled = os.getenv("TELEGRAM_ENABLED", "true").strip().lower() in {
        "1", "true", "yes", "on"
    }
    return bool(
        enabled
        and os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        and os.getenv("TELEGRAM_CHAT_ID", "").strip()
    )


def send_telegram_message(
    message: str, *, parse_mode: str | None = None, timeout: float = 10.0
) -> bool:
    """Send Telegram notification. Delivery failures never raise to callers."""
    _load_dotenv()
    if not is_enabled():
        return False

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    payload: dict[str, Any] = {"chat_id": chat_id, "text": str(message)[:4000]}
    if parse_mode:
        payload["parse_mode"] = parse_mode

    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=urllib.parse.urlencode(payload).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return bool(json.loads(response.read().decode("utf-8")).get("ok"))
    except Exception:
        logger.exception("Telegram delivery failed")
        return False


def notify(title: str, message: str, level: str = "INFO") -> bool:
    icons = {
        "INFO": "ℹ️", "WARNING": "⚠️", "ERROR": "❌",
        "SUCCESS": "✅", "STARTUP": "🚀",
    }
    return send_telegram_message(
        f"{icons.get(level.upper(), 'ℹ️')} {title}\n{message}"
    )
