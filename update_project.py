# update_project.py
"""Safely update the consumer-agent checkout and restart the service.

Usage:
    myenv/bin/python update_project.py
    UPDATE_DEBUG_MODE=true myenv/bin/python update_project.py

Runtime data under storage/ is deliberately preserved by this updater.
"""
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_DIR = Path(__file__).resolve().parent
START_SCRIPT = "start.sh"
STOP_SCRIPT = "stop.sh"
LOGS_DIR = PROJECT_DIR / "logs"
META_DATA_DIR = PROJECT_DIR / "meta_data"
TIMEZONE = "Asia/Kolkata"
DEBUG_MODE = os.getenv("UPDATE_DEBUG_MODE", "false").strip().lower() == "true"


def send_telegram(title: str, message: str, level: str = "INFO") -> None:
    """Best-effort update notification using the application's Telegram service."""
    if not DEBUG_MODE:
        return
    try:
        from services.telegram_service import TelegramService

        emoji = {
            "INFO": "ℹ️",
            "WARNING": "⚠️",
            "ERROR": "❌",
            "SUCCESS": "✅",
            "STARTUP": "🚀",
        }.get(level.upper(), "ℹ️")
        TelegramService().send_message(f"{emoji} {title}\n{message}")
    except Exception as error:
        # Update must remain usable when Telegram is not configured/reachable.
        print(f"WARNING: Telegram notification skipped: {type(error).__name__}: {error}")


def run_command(command: list[str], step_name: str, check: bool = True) -> bool:
    print(f"\n> {' '.join(command)}")
    try:
        result = subprocess.run(command, cwd=PROJECT_DIR, check=False)
    except OSError as error:
        print(f"ERROR: {step_name} could not run: {error}")
        send_telegram(step_name, str(error), "ERROR")
        if check:
            raise
        return False

    if result.returncode:
        message = f"{step_name} failed (exit code {result.returncode})."
        print(f"ERROR: {message}")
        send_telegram(step_name, message, "ERROR")
        if check:
            raise subprocess.CalledProcessError(result.returncode, command)
        return False

    send_telegram(step_name, f"{step_name} completed.", "INFO")
    return True


def backup_logs() -> None:
    if not LOGS_DIR.exists():
        return
    META_DATA_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(ZoneInfo(TIMEZONE)).strftime("%Y%m%d_%H%M%S")
    archive_base = META_DATA_DIR / f"logs_{stamp}"
    archive = Path(shutil.make_archive(str(archive_base), "zip", root_dir=PROJECT_DIR, base_dir="logs"))
    print(f"Logs backup created: {archive}")
    shutil.rmtree(LOGS_DIR)


def main() -> None:
    print("==========================================")
    print("  Consumer Agent — Project Update")
    print("==========================================")
    print(f"Project: {PROJECT_DIR}")
    print(f"Runtime storage will be preserved: {PROJECT_DIR / 'storage'}")
    send_telegram("Project Update Started", PROJECT_DIR.name, "STARTUP")

    backup_logs()

    stop_path = PROJECT_DIR / STOP_SCRIPT
    start_path = PROJECT_DIR / START_SCRIPT
    if stop_path.exists():
        run_command(["bash", STOP_SCRIPT], "Application Stop", check=False)

    run_command(["git", "fetch", "--all"], "Git Fetch")
    # Keep this branch's local deployment configuration and untracked runtime state.
    run_command(["git", "reset", "--hard", "HEAD"], "Git Reset")
    run_command(["git", "clean", "-fd", "-e", ".env", "-e", "storage/", "-e", "meta_data/", "-e", "myenv/"], "Git Clean")
    run_command(["git", "pull", "--ff-only"], "Git Pull")

    if start_path.exists():
        run_command(["chmod", "+x", START_SCRIPT], "Start Script Permission Update")
    if stop_path.exists():
        run_command(["chmod", "+x", STOP_SCRIPT], "Stop Script Permission Update")
    run_command(["git", "status", "--short", "--branch"], "Final Git Status")

    if start_path.exists():
        run_command(["bash", START_SCRIPT], "Application Start")
    else:
        raise FileNotFoundError(f"{START_SCRIPT} not found")
    send_telegram("Project Update Completed", "Application update and startup finished.", "SUCCESS")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Update interrupted.")
        raise SystemExit(130)
    except Exception as error:
        print(f"Project update failed: {type(error).__name__}: {error}", file=sys.stderr)
        send_telegram("Project Update Failed", str(error), "ERROR")
        raise SystemExit(1)
