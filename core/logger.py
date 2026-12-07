"""Centralized console, per-module and combined project logging."""
import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from config import settings

_CONFIGURED_LOGGERS: set[str] = set()
_COMBINED_LOG_HANDLER = None
_COMBINED_TEXT_HANDLER = None


def _formatter():
    return logging.Formatter(
        "%(asctime)s [%(levelname)s] [%(name)s] [%(filename)s:%(lineno)d] [%(funcName)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _file_handler(path: Path, backups: int, formatter):
    handler = TimedRotatingFileHandler(path, when="midnight", backupCount=backups, encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(formatter)
    return handler


def _combined_handlers(log_dir: Path, text_dir: Path, formatter):
    global _COMBINED_LOG_HANDLER, _COMBINED_TEXT_HANDLER
    if _COMBINED_LOG_HANDLER is None:
        _COMBINED_LOG_HANDLER = _file_handler(log_dir / "opc_watcher.log", 14, formatter)
        _COMBINED_TEXT_HANDLER = _file_handler(text_dir / "opc_watcher.txt", 14, formatter)
    return _COMBINED_LOG_HANDLER, _COMBINED_TEXT_HANDLER


def get_logger(name: str) -> logging.Logger:
    module_name = name.rsplit(".", 1)[-1]
    logger_name = f"opc_watcher.{name}"
    logger = logging.getLogger(logger_name)
    if logger_name in _CONFIGURED_LOGGERS:
        return logger

    log_dir = Path(settings.log_dir)
    text_dir = log_dir.parent / "logs_text"
    log_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)
    formatter = _formatter()

    logger.setLevel(getattr(logging, settings.log_level, logging.DEBUG))
    logger.propagate = False
    console = logging.StreamHandler()
    console.setLevel(getattr(logging, settings.log_console_level, logging.INFO))
    console.setFormatter(formatter)
    logger.addHandler(console)

    logger.addHandler(_file_handler(log_dir / f"{module_name}.log", 7, formatter))
    logger.addHandler(_file_handler(text_dir / f"{module_name}.txt", 7, formatter))
    combined, combined_text = _combined_handlers(log_dir, text_dir, formatter)
    logger.addHandler(combined)
    logger.addHandler(combined_text)

    _CONFIGURED_LOGGERS.add(logger_name)
    return logger
