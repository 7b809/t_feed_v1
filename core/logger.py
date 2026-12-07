"""Centralized console, combined-file and per-module logging."""
import logging
import os
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from config import settings

_CONFIGURED_LOGGERS: set[str] = set()


def get_logger(name: str) -> logging.Logger:
    module_name = name.rsplit(".", 1)[-1]
    logger_name = f"opc_watcher.{name}"
    logger = logging.getLogger(logger_name)
    if logger_name in _CONFIGURED_LOGGERS:
        return logger

    log_dir = Path(settings.log_dir)
    text_dir = log_dir / "logs_text"
    text_dir.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logger.setLevel(getattr(logging, settings.log_level, logging.DEBUG))
    logger.propagate = False

    console = logging.StreamHandler()
    console.setLevel(getattr(logging, settings.log_console_level, logging.INFO))
    console.setFormatter(formatter)

    combined = TimedRotatingFileHandler(
        log_dir / "opc_watcher.log",
        when="midnight",
        backupCount=14,
        encoding="utf-8",
    )
    combined.setLevel(logging.DEBUG)
    combined.setFormatter(formatter)

    module_file = TimedRotatingFileHandler(
        text_dir / f"{module_name}.txt",
        when="midnight",
        backupCount=7,
        encoding="utf-8",
    )
    module_file.setLevel(logging.DEBUG)
    module_file.setFormatter(formatter)

    logger.addHandler(console)
    logger.addHandler(combined)
    logger.addHandler(module_file)
    _CONFIGURED_LOGGERS.add(logger_name)
    return logger
