from __future__ import annotations

import logging
import os
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = Path(os.getenv("APP_LOG_DIR", PROJECT_ROOT / "logs"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
TIMEZONE = ZoneInfo(os.getenv("APP_TIMEZONE", "Asia/Kolkata"))


class ISTFormatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        from datetime import datetime
        return datetime.fromtimestamp(record.created, TIMEZONE).strftime(
            datefmt or "%Y-%m-%d %H:%M:%S %Z"
        )


def get_logger(name: str, log_file: str = "signal_analysis.log") -> logging.Logger:
    logger = logging.getLogger(name)
    if getattr(logger, "_signal_logger_configured", False):
        return logger

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    level = getattr(logging, LOG_LEVEL, logging.INFO)
    formatter = ISTFormatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")

    file_handler = TimedRotatingFileHandler(
        LOG_DIR / log_file, when="midnight", interval=1,
        backupCount=14, encoding="utf-8", delay=True,
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(level)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.setLevel(level)

    logger.setLevel(level)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.propagate = False
    logger._signal_logger_configured = True  # type: ignore[attr-defined]
    return logger
