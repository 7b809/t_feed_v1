"""Environment-backed configuration loaded once at process startup."""
from pathlib import Path
import os
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()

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

EMA_BASE_URL = _env("EMA_BASE_URL").rstrip("/")
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _env("TELEGRAM_CHAT_ID")
INSTRUMENT_API_MAX_ATTEMPTS = max(1, int(_env("INSTRUMENT_API_MAX_ATTEMPTS", "10")))
INSTRUMENT_API_RETRY_SECONDS = max(1, int(_env("INSTRUMENT_API_RETRY_SECONDS", "30")))
ISOLATED_STORAGE_FILE = PROJECT_ROOT / "storage" / "isolated" / "instruments_data.json"
