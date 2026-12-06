"""Environment-backed configuration for the Upstox order sandbox service."""
from __future__ import annotations

import logging
import os
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# MongoDB
#
# The ``*_COLLECTION`` values below are collection *names* (strings), not
# PyMongo collection objects. Code that needs to run queries must use the
# lazy accessors defined at the bottom of this section:
#
#     from core.config import get_orders_collection
#     get_orders_collection().update_one(...)
#
# Calling PyMongo methods directly on the raw string
# (``ORDERS_COLLECTION.update_one(...)``) raises
# ``AttributeError: 'str' object has no attribute 'update_one'`` — which is
# the failure that used to break the daily order ledger before this was fixed.
#
# The helpers defer-import ``core.mongo_client`` to avoid a circular import
# (``mongo_client`` imports the Mongo settings above at module load).
# ---------------------------------------------------------------------------
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "UPSTOX_APP_V2")
APP_TOKENS_COLLECTION = os.getenv("APP_TOKENS_COLLECTION", "app_tokens")
TOKEN_DOC_ID = os.getenv("TOKEN_DOC_ID", "upstox_access_token")
ORDERS_COLLECTION = os.getenv("ORDERS_COLLECTION", "sandbox_orders")


def _get_collection(name: str):
    """Lazily resolve a PyMongo collection by name.

    Deferred import of ``core.mongo_client`` avoids the circular import that
    would otherwise exist (mongo_client imports Mongo settings from this
    module). Safe to call at any point in the app lifecycle.
    """
    from core.mongo_client import get_mongo_db

    return get_mongo_db()[name]


def get_orders_collection():
    """Return the daily sandbox-orders collection (PyMongo object)."""
    return _get_collection(ORDERS_COLLECTION)


def get_tokens_collection():
    """Return the app_tokens collection (Upstox access-token storage)."""
    return _get_collection(APP_TOKENS_COLLECTION)


# Upstox SDK and trade-safety controls.
# UPSTOX_API_VERSION must be "1.0" or "2.0". An empty value from .env
# (e.g. a line `UPSTOX_API_VERSION=` with nothing after the '=') is
# silently returned by os.getenv as "" rather than falling back to the
# default; the Upstox SDK then raises ValueError from UserApi.get_profile
# before any HTTP request is made. Sanitize here so the rest of the app
# can trust the value.
_RAW_UPSTOX_API_VERSION = (os.getenv("UPSTOX_API_VERSION") or "2.0").strip()
if _RAW_UPSTOX_API_VERSION not in {"1.0", "2.0"}:
    # Logging before core.logger is importable (circular import) — use the
    # standard library logger so the warning at least reaches stderr if
    # anything is configured.
    logging.getLogger(__name__).warning(
        "Invalid UPSTOX_API_VERSION=%r in .env; falling back to '2.0' "
        "(valid values: '1.0', '2.0')",
        _RAW_UPSTOX_API_VERSION,
    )
    _RAW_UPSTOX_API_VERSION = "2.0"
UPSTOX_API_VERSION = _RAW_UPSTOX_API_VERSION

UPSTOX_SANDBOX = env_bool("UPSTOX_SANDBOX", False)
TRADING_ENABLED = env_bool("TRADING_ENABLED", False)
# GTT has its own switch so enabling live GTT does not enable regular orders.
GTT_ENABLED = env_bool("GTT_ENABLED", True)
# Independent permission for normal GTT cancellation (not the Orderflow square-off cleanup).
GTT_CANCEL_ENABLED = env_bool("GTT_CANCEL_ENABLED", True)
DEFAULT_ORDER_QUANTITY = int(os.getenv("DEFAULT_ORDER_QUANTITY", "65"))
DEFAULT_TRANSACTION_TYPE = os.getenv("DEFAULT_TRANSACTION_TYPE", "BUY").upper()
DEFAULT_PRODUCT = os.getenv("DEFAULT_PRODUCT", "I").upper()
DEFAULT_ORDER_TYPE = os.getenv("DEFAULT_ORDER_TYPE", "MARKET").upper()
DEFAULT_VALIDITY = os.getenv("DEFAULT_VALIDITY", "DAY").upper()

# Runtime folders.
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
if not DATA_DIR.is_absolute():
    DATA_DIR = (PROJECT_ROOT / DATA_DIR).resolve()
ORDERS_DATA_DIR = DATA_DIR / "orders"
LOGS_DIR = PROJECT_ROOT / os.getenv("LOGS_DIR", "logs")
LOGS_TEXT_DIR = PROJECT_ROOT / os.getenv("LOGS_TEXT_DIR", "logs_text")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# Network binding. By default the service listens on all interfaces.
ENABLE_IP_BINDING = env_bool("ENABLE_IP_BINDING", False)
BIND_IP = os.getenv("BIND_IP", "127.0.0.1").strip()
API_HOST = BIND_IP if ENABLE_IP_BINDING else "0.0.0.0"

# Port precedence: API_PORT > APP_PORT > 8004.
API_PORT = int(
    os.getenv("API_PORT", os.getenv("APP_PORT", "8004"))
)
TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata")

# Daily MEGA data backup (mirrors isolation_v1 configuration).
DAILY_DATA_BACKUP_ENABLED = env_bool("DAILY_DATA_BACKUP_ENABLED", True)
DAILY_DATA_BACKUP_DIR = os.getenv("DAILY_DATA_BACKUP_DIR", "./backups")
DAILY_DATA_BACKUP_HOUR = int(os.getenv("DAILY_DATA_BACKUP_HOUR", "16"))
DAILY_DATA_BACKUP_MINUTE = int(os.getenv("DAILY_DATA_BACKUP_MINUTE", "5"))
DAILY_DATA_BACKUP_DAYS = os.getenv("DAILY_DATA_BACKUP_DAYS", "mon-fri").strip()
DAILY_DATA_BACKUP_COLLECTION = os.getenv(
    "DAILY_DATA_BACKUP_COLLECTION", "daily_data_backup_state"
)
MEGA_ENABLED = env_bool("MEGA_ENABLED", True)
MEGA_EMAIL = os.getenv("MEGA_EMAIL", "").strip()
MEGA_PASSWORD = os.getenv("MEGA_PASSWORD", "").strip()
MEGA_BACKUP_ROOT = os.getenv("MEGA_BACKUP_ROOT", "sandbox_v1").strip().strip("/")
APP_NAME = os.getenv("APP_NAME", "sandbox_v1").strip() or "sandbox_v1"


def get_daily_data_backup_collection():
    """Return the daily_data_backup_state collection (PyMongo object)."""
    return _get_collection(DAILY_DATA_BACKUP_COLLECTION)


# Optional Telegram notifications (isolation_v1-compatible settings).
TELEGRAM_ENABLED = env_bool("TELEGRAM_ENABLED", True)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# Upstox instrument search client and local cache.
UPSTOX_USER_AGENT = os.getenv(
    "UPSTOX_USER_AGENT", "sandbox_v1/1.0 (Upstox instrument-search integration)"
).strip()
UPSTOX_HTTP_TIMEOUT_SECONDS = max(3, int(os.getenv("UPSTOX_HTTP_TIMEOUT_SECONDS", "12")))
UPSTOX_INSTRUMENT_CACHE_ENABLED = env_bool("UPSTOX_INSTRUMENT_CACHE_ENABLED", True)
UPSTOX_INSTRUMENT_CACHE_MAX_STALE_SECONDS = max(
    0, int(os.getenv("UPSTOX_INSTRUMENT_CACHE_MAX_STALE_SECONDS", "604800"))
)

# Periodic Upstox token validation.
TOKEN_CHECK_ENABLED = env_bool("TOKEN_CHECK_ENABLED", True)
TOKEN_CHECK_INTERVAL_MINUTES = max(
    1, int(os.getenv("TOKEN_CHECK_INTERVAL_MINUTES", "30"))
)

ORDERS_VERBOSE: bool = os.getenv("ORDERS_VERBOSE", "false").lower() in ("1", "true", "yes")

# Server-to-server authentication for external trading integrations.
# One shared 32-character secret is configured on the source project and
# supplied in each external API JSON payload as "api_token".
EXTERNAL_API_AUTH_ENABLED = env_bool("EXTERNAL_API_AUTH_ENABLED", False)
EXTERNAL_API_SOURCE_TOKEN = os.getenv("EXTERNAL_API_SOURCE_TOKEN", "").strip()

# Header-authenticated index market-data API.
# Reuse the one canonical external integration secret; do not maintain a
# second credential that can drift out of sync with EXTERNAL_API_SOURCE_TOKEN.

# Separate permission for authenticated Orderflow cleanup operations. This does
# not enable normal dashboard order placement and never enables account-wide exit-all.
ORDERFLOW_CLEANUP_ENABLED = env_bool("ORDERFLOW_CLEANUP_ENABLED", False)


# Daily account P&L guard. Target and lock date use the configured Asia/Kolkata timezone.
DAILY_PROFIT_GUARD_ENABLED = env_bool("DAILY_PROFIT_GUARD_ENABLED", True)
DAILY_PROFIT_TARGET = float(os.getenv("DAILY_PROFIT_TARGET", "2000"))
if DAILY_PROFIT_TARGET <= 0:
    raise ValueError("DAILY_PROFIT_TARGET must be greater than zero")
DAILY_PROFIT_INCLUDE_UNREALISED = env_bool("DAILY_PROFIT_INCLUDE_UNREALISED", True)
DAILY_PROFIT_GUARD_FAIL_CLOSED = env_bool("DAILY_PROFIT_GUARD_FAIL_CLOSED", True)
DAILY_PROFIT_LOCKOUT_UNTIL_NEXT_DAY = env_bool("DAILY_PROFIT_LOCKOUT_UNTIL_NEXT_DAY", True)
DAILY_PROFIT_GUARD_COLLECTION = os.getenv(
    "DAILY_PROFIT_GUARD_COLLECTION", "daily_profit_guard"
).strip() or "daily_profit_guard"

BUGDET_MIN = float(os.getenv("BUGDET_MIN", "60"))
BUGDET_MAX = float(os.getenv("BUGDET_MAX", "70"))

# Daily NIFTY Supertrend signal execution. The task is opt-in, and the global
# TRADING_ENABLED flag remains a separate execution kill switch.
INDEX_SIGNAL_AUTO_TRADE_ENABLED = env_bool("INDEX_SIGNAL_AUTO_TRADE_ENABLED", False)
INDEX_SIGNAL_AUTO_TRADE_DAYS = os.getenv("INDEX_SIGNAL_AUTO_TRADE_DAYS", "mon-fri").strip() or "mon-fri"
INDEX_SIGNAL_AUTO_TRADE_HOUR = int(os.getenv("INDEX_SIGNAL_AUTO_TRADE_HOUR", "15"))
INDEX_SIGNAL_AUTO_TRADE_MINUTE = int(os.getenv("INDEX_SIGNAL_AUTO_TRADE_MINUTE", "39"))
INDEX_SIGNAL_AUTO_TRADE_SECOND = int(os.getenv("INDEX_SIGNAL_AUTO_TRADE_SECOND", "10"))
# Separate signal windows evaluated by the 15:39:10 IST scheduled run.
# The underlying index is informational; only fresh CE/PE signals drive orders.
INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_START = os.getenv(
    "INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_START", "15:20:10"
).strip()
INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_END = os.getenv(
    "INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_END", "15:29:10"
).strip()
INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_START = os.getenv(
    "INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_START", "15:30:10"
).strip()
INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_END = os.getenv(
    "INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_END", "15:39:10"
).strip()
INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY = os.getenv(
    "INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY", "NSE_INDEX|Nifty 50"
).strip() or "NSE_INDEX|Nifty 50"
INDEX_SIGNAL_AUTO_TRADE_COLLECTION = os.getenv(
    "INDEX_SIGNAL_AUTO_TRADE_COLLECTION", "index_signal_auto_trade_runs"
).strip() or "index_signal_auto_trade_runs"


def get_index_signal_auto_trade_collection():
    """Return the daily auto-trade idempotency/audit collection."""
    return _get_collection(INDEX_SIGNAL_AUTO_TRADE_COLLECTION)


# Immutable daily Supertrend report archive. Kept separate from the
# idempotency/lock collection so reporting history cannot affect execution.
DAILY_SUPERTREND_SIGNAL_REPORT_COLLECTION = os.getenv(
    "DAILY_SUPERTREND_SIGNAL_REPORT_COLLECTION",
    "daily_supertrend_signal_reports",
).strip() or "daily_supertrend_signal_reports"


def get_daily_supertrend_signal_report_collection():
    """Return the immutable daily Supertrend report collection."""
    return _get_collection(DAILY_SUPERTREND_SIGNAL_REPORT_COLLECTION)


def get_daily_profit_guard_collection():
    """Return the daily_profit_guard collection (PyMongo object)."""
    return _get_collection(DAILY_PROFIT_GUARD_COLLECTION)

# ---------------------------------------------------------------------------
# Late-session NIFTY options strategy report (report-only; does not place orders).
# Exchange timings are configurable because NSE session timings changed from
# 2026-12-07. On/after the effective date, non-expiring index derivatives
# close at 15:45 IST while index contracts expiring that day close at 15:30.
# Before the effective date, the supplied previous schedule closes at 15:40.
# ---------------------------------------------------------------------------
LATE_SESSION_OPTIONS_REPORT_ENABLED = env_bool("LATE_SESSION_OPTIONS_REPORT_ENABLED", True)
LATE_SESSION_OPTIONS_REPORT_HOUR = int(os.getenv("LATE_SESSION_OPTIONS_REPORT_HOUR", "15"))
LATE_SESSION_OPTIONS_REPORT_MINUTE = int(os.getenv("LATE_SESSION_OPTIONS_REPORT_MINUTE", "40"))
LATE_SESSION_OPTIONS_REPORT_SECOND = int(os.getenv("LATE_SESSION_OPTIONS_REPORT_SECOND", "10"))
LATE_SESSION_OPTIONS_INDEX_WINDOW_START = os.getenv(
    "LATE_SESSION_OPTIONS_INDEX_WINDOW_START", "15:00:00"
).strip()
LATE_SESSION_OPTIONS_INDEX_WINDOW_END = os.getenv(
    "LATE_SESSION_OPTIONS_INDEX_WINDOW_END", "15:29:00"
).strip()
LATE_SESSION_OPTIONS_OPTION_WINDOW_START = os.getenv(
    "LATE_SESSION_OPTIONS_OPTION_WINDOW_START", "15:00:00"
).strip()
LATE_SESSION_OPTIONS_OPTION_WINDOW_END = os.getenv(
    "LATE_SESSION_OPTIONS_OPTION_WINDOW_END", "15:39:00"
).strip()
LATE_SESSION_OPTIONS_TIMINGS_EFFECTIVE_DATE = os.getenv(
    "LATE_SESSION_OPTIONS_TIMINGS_EFFECTIVE_DATE", "2026-12-07"
).strip()
LATE_SESSION_OPTIONS_NORMAL_CLOSE = os.getenv(
    "LATE_SESSION_OPTIONS_NORMAL_CLOSE", "15:45:00"
).strip()
LATE_SESSION_OPTIONS_EXPIRY_CLOSE = os.getenv(
    "LATE_SESSION_OPTIONS_EXPIRY_CLOSE", "15:30:00"
).strip()
LATE_SESSION_OPTIONS_PREVIOUS_CLOSE = os.getenv(
    "LATE_SESSION_OPTIONS_PREVIOUS_CLOSE", "15:40:00"
).strip()
LATE_SESSION_OPTIONS_COLLECTION = os.getenv(
    "LATE_SESSION_OPTIONS_COLLECTION", "late_session_options_reports"
).strip() or "late_session_options_reports"


def get_late_session_options_collection():
    """Return the late-session strategy report/idempotency collection."""
    return _get_collection(LATE_SESSION_OPTIONS_COLLECTION)

