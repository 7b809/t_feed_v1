"""Environment-backed configuration loaded once at process startup."""
from pathlib import Path
import os
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")
def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()
def _bool(name: str, default: str = "false") -> bool:
    return _env(name, default).lower() in {"1", "true", "yes", "on"}

APP_NAME = _env("APP_NAME", "consumer-agent")
APP_ENV = _env("APP_ENV", "development")
API_HOST = _env("API_HOST", "0.0.0.0")
API_PORT = int(_env("API_PORT", "8001"))
TIMEZONE = _env("TIMEZONE", "Asia/Kolkata")
LOG_LEVEL = _env("LOG_LEVEL", "INFO").upper()
LOG_DIR = Path(_env("LOG_DIR", "logs"))
if not LOG_DIR.is_absolute():
    LOG_DIR = PROJECT_ROOT / LOG_DIR
MONGO_URI = _env("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB_NAME = _env("MONGO_DB_NAME", "UPSTOX_APP_V2")
APP_TOKENS_COLLECTION = _env("APP_TOKENS_COLLECTION", "app_tokens")
UPSTOX_TOKEN_DOCUMENT_ID = _env("UPSTOX_TOKEN_DOCUMENT_ID", "upstox_access_token")
ISOLATION_EVENTS_COLLECTION = _env("ISOLATION_EVENTS_COLLECTION", "isolation_events")
UPSTOX_API_VERSION = _env("UPSTOX_API_VERSION", "2.0")
EMA_BASE_URL = _env("EMA_BASE_URL", "https://ema.novag7.in").rstrip("/")
EMA_WS_BASE_URL = _env("EMA_WS_BASE_URL", "wss://ema.novag7.in").rstrip("/")
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _env("TELEGRAM_CHAT_ID")
INSTRUMENT_API_MAX_ATTEMPTS = max(1, int(_env("INSTRUMENT_API_MAX_ATTEMPTS", "10")))
INSTRUMENT_API_RETRY_SECONDS = max(1, int(_env("INSTRUMENT_API_RETRY_SECONDS", "30")))
WEBSOCKET_RECONNECT_SECONDS = max(1, int(_env("WEBSOCKET_RECONNECT_SECONDS", "5")))
WEBSOCKET_RECEIVE_TIMEOUT_SECONDS = max(5, int(_env("WEBSOCKET_RECEIVE_TIMEOUT_SECONDS", "30")))
SUPERTREND_INTERVAL = _env("SUPERTREND_INTERVAL", "1m")
MARKET_OPEN_HOUR = int(_env("MARKET_OPEN_HOUR", "9"))
MARKET_OPEN_MINUTE = int(_env("MARKET_OPEN_MINUTE", "15"))
MARKET_CLOSE_HOUR = int(_env("MARKET_CLOSE_HOUR", "15"))
MARKET_CLOSE_MINUTE = int(_env("MARKET_CLOSE_MINUTE", "40"))
CANDLE_FETCH_SECOND = 10
CANDLE_INTERVAL = "I1"

# TradingView webhook ingestion. One endpoint routes events by payload shape.
TRADINGVIEW_WEBHOOK_SECRET = _env("TRADINGVIEW_WEBHOOK_SECRET")
TRADINGVIEW_WEBHOOK_STORAGE_DIR = PROJECT_ROOT / "storage"

# Scheduled daily backup of storage/ to MEGA.
MEGA_ENABLED = _bool("MEGA_ENABLED", "true")
MEGA_EMAIL = _env("MEGA_EMAIL")
MEGA_PASSWORD = os.getenv("MEGA_PASSWORD", "")
MEGA_BACKUP_ROOT = _env("MEGA_BACKUP_ROOT", "consumer_agent_app").strip("/")
MEGA_BACKUP_HOUR = int(_env("MEGA_BACKUP_HOUR", "16"))
MEGA_BACKUP_MINUTE = int(_env("MEGA_BACKUP_MINUTE", "5"))
MEGA_BACKUP_WEEKDAYS = _env("MEGA_BACKUP_WEEKDAYS", "mon-fri")
MEGA_BACKUP_RETENTION = int(_env("MEGA_BACKUP_RETENTION", "10"))
MEGA_BACKUP_STAGING_DIR = Path(_env("MEGA_BACKUP_STAGING_DIR", "backups/mega"))
if not MEGA_BACKUP_STAGING_DIR.is_absolute():
    MEGA_BACKUP_STAGING_DIR = PROJECT_ROOT / MEGA_BACKUP_STAGING_DIR
if MEGA_BACKUP_HOUR not in range(24) or MEGA_BACKUP_MINUTE not in range(60):
    raise ValueError("Invalid MEGA_BACKUP_HOUR/MINUTE")
if MEGA_BACKUP_RETENTION < 1:
    raise ValueError("MEGA_BACKUP_RETENTION must be >= 1")
if MEGA_ENABLED and bool(MEGA_EMAIL) != bool(MEGA_PASSWORD):
    raise ValueError("MEGA_EMAIL and MEGA_PASSWORD must both be configured together")

WEBSOCKET_STORAGE_DIR = PROJECT_ROOT / "storage" / "websockets_feed"
ISOLATED_STORAGE_DIR = PROJECT_ROOT / "storage" / "isolated"
ISOLATED_STORAGE_FILE = ISOLATED_STORAGE_DIR / "instruments_data.json"
CANDLES_STORAGE_DIR = ISOLATED_STORAGE_DIR / "candles_data"
