from __future__ import annotations

import os
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen
from zoneinfo import ZoneInfo

PROJECT_DIR = Path(__file__).resolve().parent
APP_NAME = "nifty_signal_analysis_api"
APP_PORT = int(os.getenv("PORT", "8006"))
HEALTH_URL = f"http://127.0.0.1:{APP_PORT}/health"
BRANCH = os.getenv("UPDATE_BRANCH", "snapshot_v1")
VENV_DIR = PROJECT_DIR / os.getenv("VENV_DIR", "myenv")
PYTHON = VENV_DIR / "bin" / "python"
LOGS_DIR = PROJECT_DIR / "logs"
BACKUP_DIR = PROJECT_DIR / "meta_data" / "logs_backup"
TIMEZONE = ZoneInfo("Asia/Kolkata")
logger = None
DEBUG_MODE = os.getenv("UPDATE_DEBUG_MODE", "false").strip().lower() == "true"

ACTIONS = [
    "Preflight checks: repository, branch, scripts, Python and requirements",
    "Create a timestamped backup of existing logs (retain original logs)",
    "Stop the currently running FastAPI application",
    f"Fetch latest Git references from origin for branch {BRANCH}",
    f"Fast-forward pull origin/{BRANCH} (no forced reset and no git clean)",
    "Install/update Python dependencies in the project virtual environment",
    "Apply executable permissions to start.sh and stop.sh",
    "Start api.main:app on port 8006 with exactly one Uvicorn worker",
    "Wait for /health and verify that the service is healthy",
    "Write update audit logs and send Telegram lifecycle notifications when configured",
]


def setup_logger():
    sys.path.insert(0, str(PROJECT_DIR))
    from core.logger import get_logger
    return get_logger("signal_analysis.update", "update_project.log")


def telegram(title: str, message: str, level: str = "INFO") -> None:
    if not DEBUG_MODE:
        return
    try:
        from core.telegram_notifier import notify
        notify(title, message, level)
    except Exception:
        if logger:
            logger.exception("Telegram notification helper failed")


def run(command: list[str], label: str) -> None:
    logger.info("ACTION START: %s | command=%s", label, " ".join(command))
    result = subprocess.run(command, cwd=PROJECT_DIR, text=True)
    if result.returncode:
        logger.error("ACTION FAILED: %s | exit_code=%s", label, result.returncode)
        telegram(f"{label} failed", f"Exit code: {result.returncode}", "ERROR")
        raise subprocess.CalledProcessError(result.returncode, command)
    logger.info("ACTION COMPLETE: %s", label)


def print_action_checklist() -> None:
    print("\n" + "=" * 76)
    print(f"  {APP_NAME} | MANDATORY UPDATE ACTIONS")
    print("=" * 76)
    for index, action in enumerate(ACTIONS, 1):
        print(f"[{index:02d}/{len(ACTIONS):02d}] {action}")
    print("=" * 76 + "\n")


def preflight() -> None:
    required = [
        "start.sh", "stop.sh", "requirements.txt", "api/main.py",
        "run_analysis.py", "schema.json", "prompt.txt",
    ]
    missing = [name for name in required if not (PROJECT_DIR / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Required files are missing: {', '.join(missing)}")

    branch = subprocess.check_output(
        ["git", "branch", "--show-current"], cwd=PROJECT_DIR, text=True
    ).strip()
    if branch != BRANCH:
        raise RuntimeError(
            f"Current branch is '{branch}', expected '{BRANCH}'. "
            "Set UPDATE_BRANCH only when intentionally changing the deployment branch."
        )

    dirty = subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=PROJECT_DIR, text=True
    ).strip()
    if dirty:
        raise RuntimeError(
            "Working tree contains local changes. Commit or stash them before updating. "
            "This updater will not discard local modifications."
        )

    if not VENV_DIR.exists():
        logger.info("Creating virtual environment at %s", VENV_DIR)
        subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], check=True, cwd=PROJECT_DIR)
    if not PYTHON.is_file():
        raise FileNotFoundError(f"Virtual environment Python is missing: {PYTHON}")


def backup_logs() -> Path | None:
    if not LOGS_DIR.is_dir():
        logger.info("No logs directory found; backup skipped.")
        return None
    log_files = [path for path in LOGS_DIR.rglob("*") if path.is_file()]
    if not log_files:
        logger.info("Logs directory is empty; backup skipped.")
        return None

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(TIMEZONE).strftime("%Y%m%d_%H%M%S")
    archive = BACKUP_DIR / f"logs_{stamp}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for path in log_files:
            tar.add(path, arcname=path.relative_to(PROJECT_DIR))
    logger.info("Logs backup created and original logs retained: %s", archive)
    return archive


def wait_for_health(timeout: int = 45) -> None:
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            with urlopen(HEALTH_URL, timeout=3) as response:
                if response.status == 200:
                    logger.info("Health check passed: %s", HEALTH_URL)
                    return
        except Exception as exc:
            last_error = exc
        time.sleep(1)
    raise TimeoutError(f"Health check failed for {HEALTH_URL}; last error: {last_error}")


def main() -> int:
    global logger
    try:
        logger = setup_logger()
        print_action_checklist()
        started = datetime.now(TIMEZONE)
        logger.info("UPDATE START | app=%s branch=%s port=%s", APP_NAME, BRANCH, APP_PORT)
        telegram("Project update started", f"App: {APP_NAME}\nBranch: {BRANCH}\nPort: {APP_PORT}", "STARTUP")

        preflight()
        archive = backup_logs()

        run(["bash", "stop.sh"], "Stop application")
        run(["git", "fetch", "origin", BRANCH], "Git fetch")
        run(["git", "pull", "--ff-only", "origin", BRANCH], "Git fast-forward pull")
        run([str(PYTHON), "-m", "pip", "install", "--upgrade", "pip"], "Upgrade pip")
        run([str(PYTHON), "-m", "pip", "install", "-r", "requirements.txt"], "Install requirements")
        run(["chmod", "+x", "start.sh", "stop.sh"], "Set script permissions")
        run(["bash", "start.sh"], "Start application")
        wait_for_health()

        elapsed = (datetime.now(TIMEZONE) - started).total_seconds()
        logger.info("UPDATE SUCCESS | duration=%.2fs | backup=%s", elapsed, archive)
        telegram(
            "Project update completed",
            f"App: {APP_NAME}\nBranch: {BRANCH}\nPort: {APP_PORT}\nDuration: {elapsed:.1f}s\nLog backup: {archive or 'not required'}",
            "SUCCESS",
        )
        print(f"SUCCESS: {APP_NAME} is healthy on port {APP_PORT}.")
        return 0

    except KeyboardInterrupt:
        if logger:
            logger.warning("Update interrupted by user.")
        telegram("Project update interrupted", f"App: {APP_NAME}", "WARNING")
        return 130
    except Exception as exc:
        if logger:
            logger.exception("Project update failed: %s", exc)
        else:
            print(f"Project update failed: {exc}", file=sys.stderr)
        telegram("Project update failed", f"App: {APP_NAME}\nSee logs/update_project.log for details.", "ERROR")
        print("ERROR: Project update failed. Review logs/update_project.log.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
