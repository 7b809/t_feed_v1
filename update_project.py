"""Safely update and restart the OPC option-chain streaming service."""
import logging
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"
BACKUP_DIR = ROOT / "meta_data"
IST = ZoneInfo("Asia/Kolkata")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] [project_update] %(message)s",
)
logger = logging.getLogger("project_update")


def run(command: list[str], label: str) -> None:
    logger.info("Starting: %s", label)
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode:
        raise RuntimeError(f"{label} failed with exit code {result.returncode}")
    logger.info("Completed: %s", label)


def backup_logs() -> None:
    if not LOG_DIR.exists():
        logger.info("No logs directory exists; skipping backup")
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(IST).strftime("%Y%m%d_%H%M%S")
    archive = shutil.make_archive(str(BACKUP_DIR / f"logs_{stamp}"), "zip", root_dir=ROOT, base_dir="logs")
    logger.info("Logs backup created: %s", archive)


def main() -> int:
    logger.info("Project update started: %s", ROOT)
    try:
        backup_logs()
        if (ROOT / "stop.sh").exists():
            run(["bash", "stop.sh"], "Stop service")
        run(["git", "fetch", "--all", "--prune"], "Git fetch")
        run(["git", "pull", "--ff-only"], "Git fast-forward pull")
        run(["chmod", "+x", "start.sh", "stop.sh"], "Set script permissions")
        run(["bash", "start.sh"], "Start service")
        logger.info("Project update completed")
        return 0
    except KeyboardInterrupt:
        logger.warning("Project update interrupted")
        return 130
    except Exception:
        logger.exception("Project update failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
