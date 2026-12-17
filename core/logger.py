"""Central console and rotating-file logging."""
import logging
from logging.handlers import RotatingFileHandler
from core.config import LOG_DIR, LOG_LEVEL

_configured = False

def configure_logging() -> None:
    global _configured
    if _configured:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    if not any(getattr(h, "_consumer_agent_console", False) for h in root.handlers):
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        console._consumer_agent_console = True
        root.addHandler(console)
    if not any(getattr(h, "_consumer_agent_file", False) for h in root.handlers):
        file_handler = RotatingFileHandler(
            LOG_DIR / "consumer-agent.log", maxBytes=10 * 1024 * 1024,
            backupCount=5, encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler._consumer_agent_file = True
        root.addHandler(file_handler)
    _configured = True

def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(name)
