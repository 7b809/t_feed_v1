#!/usr/bin/env python3
"""Safely update and restart the OPC streaming service.

Run: python3 update_project.py

Fetches the selected branch and hard-resets tracked files to that fetched
revision. It never runs git clean, so untracked/ignored runtime data remains.
The existing .env is preserved even if accidentally tracked. A failed
post-update install/start/health check triggers a best-effort rollback.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"
BACKUP_DIR = ROOT / "meta_data"
VENV_DIR = ROOT / "myenv"
PYTHON = VENV_DIR / "bin" / "python"
START_SCRIPT = ROOT / "start.sh"
STOP_SCRIPT = ROOT / "stop.sh"
TIMEZONE = ZoneInfo("Asia/Kolkata")
HEALTH_ATTEMPTS = int(os.getenv("UPDATE_HEALTH_ATTEMPTS", "25"))
HEALTH_INTERVAL = float(os.getenv("UPDATE_HEALTH_INTERVAL_SECONDS", "1"))


def safe_log_text(value: object) -> str:
    """Replace this project's absolute root with a project-relative label."""
    text = str(value)
    root_text = str(ROOT)
    root_prefix = root_text + os.sep

    # Keep paths below the project root relative (for example: meta_data/file.zip).
    text = text.replace(root_prefix, "")
    # If the project root itself is printed, show only its directory name.
    text = text.replace(root_text, ROOT.name)
    return text


class ProjectPathRedactionFilter(logging.Filter):
    """Prevent absolute project paths from appearing in normal log messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = safe_log_text(record.getMessage())
        record.args = ()
        if record.exc_info:
            formatter = logging.Formatter()
            record.exc_text = safe_log_text(formatter.formatException(record.exc_info))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = safe_log_text(record.exc_text)
        return True


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] [project_update] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("project_update")
_path_filter = ProjectPathRedactionFilter()
for _handler in logging.getLogger().handlers:
    _handler.addFilter(_path_filter)


def run(command: list[str], label: str, *, check: bool = True) -> subprocess.CompletedProcess[str]:
    logger.info(">>> %s: %s", label, " ".join(command))
    result = subprocess.run(
        command, cwd=ROOT, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, check=False,
    )
    if result.stdout:
        for line in result.stdout.rstrip().splitlines():
            logger.info("[%s] %s", label, safe_log_text(line))
    if check and result.returncode:
        raise RuntimeError(f"{label} failed with exit code {result.returncode}")
    if result.returncode == 0:
        logger.info("%s completed", label)
    else:
        logger.warning("%s returned exit code %s", label, result.returncode)
    return result


def git_output(*args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=ROOT, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def config_value(name: str, default: str) -> str:
    """Read a simple .env value without executing the file as shell code."""
    if name in os.environ:
        return os.environ[name]
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return default
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == name:
            return value.strip().strip(chr(34) + chr(39)) or default
    return default


def health_url() -> str:
    host = config_value("API_HOST", "127.0.0.1")
    port = config_value("API_PORT", "8003")
    if host in {"0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
    return f"http://{host}:{port}/health"


def backup_logs() -> None:
    """Archive existing logs without moving or deleting the originals."""
    if not LOG_DIR.is_dir() or not any(LOG_DIR.iterdir()):
        logger.info("No existing logs to back up")
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(TIMEZONE).strftime("%Y%m%d_%H%M%S")
    archive = shutil.make_archive(
        str(BACKUP_DIR / f"logs_{stamp}"), "zip",
        root_dir=ROOT, base_dir="logs",
    )
    logger.info(
        "Logs backup created; original logs retained: %s",
        Path(archive).relative_to(ROOT),
    )


def ensure_virtualenv() -> None:
    if not PYTHON.is_file():
        logger.info("Creating virtual environment: %s", VENV_DIR.relative_to(ROOT))
        run(["python3", "-m", "venv", str(VENV_DIR)], "Create virtual environment")
    if not PYTHON.is_file():
        raise RuntimeError(
            f"Virtual environment Python not found: {PYTHON.relative_to(ROOT)}"
        )


def install_dependencies() -> None:
    requirements = ROOT / "requirements.txt"
    if not requirements.is_file():
        raise RuntimeError("requirements.txt is missing")
    run([str(PYTHON), "-m", "pip", "install", "--upgrade", "pip"], "Upgrade pip")
    run(
        [str(PYTHON), "-m", "pip", "install", "-r", str(requirements)],
        "Install project dependencies",
    )


def hard_reset_to_fetched_revision(commit: str) -> None:
    """Reset tracked files to the fetched commit while preserving local .env."""
    env_file = ROOT / ".env"
    backup_path: str | None = None
    if env_file.is_file():
        fd, backup_path = tempfile.mkstemp(prefix="opc-update-env-")
        os.close(fd)
        shutil.copy2(env_file, backup_path)
    try:
        run(["git", "reset", "--hard", commit], "Reset tracked files to fetched revision")
    finally:
        if backup_path:
            shutil.copy2(backup_path, env_file)
            os.unlink(backup_path)


def stop_service() -> None:
    if not STOP_SCRIPT.is_file():
        raise RuntimeError("stop.sh is missing; cannot safely stop the service")
    result = run(["bash", str(STOP_SCRIPT)], "Stop current OPC service", check=False)
    if result.returncode:
        raise RuntimeError("Could not safely stop this project's service")


def start_service() -> None:
    if not START_SCRIPT.is_file():
        raise RuntimeError("start.sh is missing")
    # Scripts are invoked with `bash`, so executable bits are unnecessary.
    # Avoid chmod here: it would dirty tracked file modes on some deployments.
    env = os.environ.copy()
    env["SKIP_DEPENDENCY_INSTALL"] = "true"
    result = subprocess.run(
        ["bash", str(START_SCRIPT)], cwd=ROOT, env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
    )
    if result.stdout:
        for line in result.stdout.rstrip().splitlines():
            logger.info("[Start service] %s", safe_log_text(line))
    if result.returncode:
        raise RuntimeError(f"start.sh failed with exit code {result.returncode}")


def wait_for_health() -> None:
    url = health_url()
    logger.info("Waiting for health endpoint: %s", url)
    last_error = "no response"
    for attempt in range(1, HEALTH_ATTEMPTS + 1):
        try:
            with urlopen(url, timeout=2) as response:
                if response.status == 200:
                    logger.info("Health check passed (HTTP 200)")
                    return
                last_error = f"HTTP {response.status}"
        except (URLError, TimeoutError, OSError) as exc:
            last_error = safe_log_text(exc)
        logger.info("Health check %s/%s: %s", attempt, HEALTH_ATTEMPTS, last_error)
        time.sleep(HEALTH_INTERVAL)
    raise RuntimeError(f"Application health check failed: {last_error}")


def rollback(previous_commit: str) -> bool:
    logger.error("Rolling back to previous commit %s", previous_commit)
    try:
        stop_service()
        run(["git", "reset", "--hard", previous_commit], "Restore previous Git revision")
        ensure_virtualenv()
        install_dependencies()
        start_service()
        wait_for_health()
        logger.warning("Rollback succeeded; previous revision is running")
        return True
    except Exception:
        logger.exception("Automatic rollback failed; manual recovery is required")
        return False


def main() -> int:
    logger.info("============================================================")
    logger.info("OPC Option Chain Streaming - project update")
    logger.info("Project: %s", ROOT.name)
    logger.info("============================================================")
    previous_commit = ""
    update_applied = False
    service_stopped = False
    try:
        if not (ROOT / ".git").exists():
            raise RuntimeError("Project directory is not a Git working tree")
        branch = os.getenv("GIT_BRANCH") or git_output("branch", "--show-current")
        remote = os.getenv("GIT_REMOTE", "origin")
        if not branch:
            raise RuntimeError("Cannot determine Git branch; set GIT_BRANCH")
        previous_commit = git_output("rev-parse", "HEAD")
        logger.info("Deploying %s/%s from %s", remote, branch, previous_commit[:12])

        # Fetch first so the exact remote revision is known before stopping.
        run(["git", "fetch", remote, branch], "Fetch latest GitHub code")
        fetched_commit = git_output("rev-parse", "FETCH_HEAD")
        logger.info("Fetched target revision: %s", fetched_commit[:12])

        backup_logs()
        stop_service()
        service_stopped = True

        # This intentionally discards tracked local edits, matching the reset-
        # based deployment flow. No `git clean` is used: untracked and ignored
        # files (including runtime data and .env) are retained.
        hard_reset_to_fetched_revision(fetched_commit)
        current_commit = git_output("rev-parse", "HEAD")
        update_applied = current_commit != previous_commit
        logger.info("Code revision: %s -> %s", previous_commit[:12], current_commit[:12])

        ensure_virtualenv()
        install_dependencies()
        start_service()
        wait_for_health()
        service_stopped = False

        logger.info("============================================================")
        logger.info("DEPLOYMENT SUCCESSFUL | commit=%s", current_commit)
        logger.info("============================================================")
        return 0
    except KeyboardInterrupt:
        logger.warning("Project update interrupted")
        return 130
    except Exception:
        logger.exception("DEPLOYMENT FAILED")
        if update_applied and previous_commit:
            if not rollback(previous_commit):
                logger.error("Previous version could not be restored automatically.")
        elif service_stopped:
            logger.warning("Update did not complete; attempting to restart the existing revision.")
            try:
                stop_service()
                start_service()
                wait_for_health()
                logger.info("Existing revision restarted successfully.")
            except Exception:
                logger.exception("Could not restart the existing revision; manual recovery is required.")
        else:
            logger.error("No new revision was applied and the service was not stopped.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
