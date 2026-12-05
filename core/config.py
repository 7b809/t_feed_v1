# core/config.py
"""Central configuration for the Instrument Isolation Service.

All values are read from environment variables (usually via a ``.env``
file loaded by :func:`dotenv.load_dotenv`) at **import time**. Every
module that needs a knob imports it from here; nothing re-reads the
environment after this module loads, so a live edit to ``.env``
requires a process restart to take effect.

Notes on specific knobs
-----------------------
``DEFERRED_STARTUP_MINUTE``
    Defaults to **18**. Values below 17 cause the deferred OR-levels
    compute to run before the 09:15 opening candle exists, producing a
    structurally-wrong ``pivot_levels`` document (yesterday's candles
    tagged with today's ``trade_date_ist``). 18 matches the recommended
    value from ``.env.example`` and the ``PIVOT_CHECK_MINUTE`` the
    scheduler uses for its 09:18 recheck.

``ISOLATION_SCAN_START_HOUR`` / ``ISOLATION_SCAN_START_MINUTE``
    These are configurable **independently** of ``MARKET_OPEN_HOUR`` /
    ``MARKET_OPEN_MINUTE`` via the ``ISOLATION_SCAN_START_*`` env vars.
    If those are absent, the values fall back to ``MARKET_OPEN_*`` —
    preserving the original behaviour where the scan window began at
    market open. Reading from ``ISOLATION_SCAN_START_*`` first lets a
    deployment delay the scan start (e.g. to 09:18) without having to
    also move the market-open boundary used elsewhere.

NSE_TRADING_HOLIDAYS
    Comma-separated NSE F&O trading holidays in ISO YYYY-MM-DD format.
    Maintained from the annual NSE holiday calendar. NIFTY weekly expiry
    is Tuesday and moves to the previous trading day when Tuesday is a
    holiday. The isolation search uses only the nearest calculated expiry
    and never falls back to a later contract.

``NIFTY_SEARCH_USE_ATM_OFFSET``
    Legacy flag from an earlier iteration. Currently unused by any
    code path in this project. Kept only for backward compatibility
    with any external scripts that may import it. Do not rely on it.

``BACKFILL_WINDOW_*``
    The window in which the startup backfill will attempt to
    reconstruct a missed isolation. Defaults to Mon–Fri 09:15–23:59
    IST — deliberately extends past market close (15:30) so a process
    that crashes mid-session and is restarted in the evening can still
    recover the missing isolation record for the day.
"""

import os
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# MongoDB
# ---------------------------------------------------------------------------
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "UPSTOX_APP_V2")

APP_TOKENS_COLLECTION = "app_tokens"
PROJECT_INFO_COLLECTION = "project_info"
ISOLATION_EVENTS_COLLECTION = os.getenv(
    "ISOLATION_EVENTS_COLLECTION", "isolation_events"
)

TOKEN_DOC_ID = "upstox_access_token"
PIVOT_DOC_ID = "pivot_levels"
ISOLATION_DOC_ID = "instrument_isolation"

# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------
TELEGRAM_ENABLED = (
    os.getenv("TELEGRAM_ENABLED", "false").strip().lower() == "true"
)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
# Isolation-created announcements use a dedicated official group target.
TELEGRAM_GROUP_ENABLED = (
    os.getenv("TELEGRAM_GROUP_ENABLED", "true").strip().lower() == "true"
)
TELEGRAM_GROUP_CHAT_ID = os.getenv("TELEGRAM_GROUP_CHAT_ID", "")

# Public chart page base URL. Instrument keys are URL-encoded per notification.
CHART_BASE_URL = os.getenv("CHART_BASE_URL", "").strip().rstrip("/")

# ---------------------------------------------------------------------------
# Upstox
# ---------------------------------------------------------------------------
UPSTOX_API_VERSION = os.getenv("UPSTOX_API_VERSION", "2.0")
UPSTOX_SEARCH_URL = os.getenv(
    "UPSTOX_SEARCH_URL", "https://api.upstox.com/v2/instruments/search"
)

INSTRUMENT_KEYS = [
    "NSE_INDEX|Nifty 50",
    "NSE_INDEX|Nifty Bank",
    "NSE_INDEX|NIFTY MID SELECT",
    "BSE_INDEX|SENSEX",
]

INDEX_METADATA = {
    "NSE_INDEX|Nifty 50": {
        "canonical": "NIFTY", "folder": "nifty",
        "underlying": "NIFTY", "trading_symbol": "NIFTY", "priority": 1,
    },
    "NSE_INDEX|Nifty Bank": {
        "canonical": "BANKNIFTY", "folder": "banknifty",
        "underlying": "NIFTY BANK", "trading_symbol": "BANKNIFTY", "priority": 2,
    },
    "NSE_INDEX|NIFTY MID SELECT": {
        "canonical": "MIDCPNIFTY", "folder": "midcpnifty",
        "underlying": "NIFTY MID SELECT", "trading_symbol": "MIDCPNIFTY", "priority": 3,
    },
    "BSE_INDEX|SENSEX": {
        "canonical": "SENSEX", "folder": "sensex",
        "underlying": "SENSEX", "trading_symbol": "SENSEX", "priority": 4,
    },
}

# ---------------------------------------------------------------------------
# Isolation strategy
# ---------------------------------------------------------------------------
STRATEGY_INDEX_PRIORITY = [
    k.strip()
    for k in os.getenv(
        "STRATEGY_INDEX_PRIORITY",
        ",".join([
            "NSE_INDEX|NIFTY MID SELECT",
            "NSE_INDEX|Nifty Bank",
            "NSE_INDEX|Nifty 50",
            "BSE_INDEX|SENSEX",
        ]),
    ).split(",")
    if k.strip()
]

STRATEGY_RELATIONAL_R3_BIAS = (
    os.getenv("STRATEGY_RELATIONAL_R3_BIAS", "CE").strip().upper()
)
STRATEGY_RELATIONAL_S3_BIAS = (
    os.getenv("STRATEGY_RELATIONAL_S3_BIAS", "PE").strip().upper()
)

ISOLATION_BIAS_SOURCE = (
    os.getenv("ISOLATION_BIAS_SOURCE", "nifty_trend").strip().lower()
)
if ISOLATION_BIAS_SOURCE not in ("nifty_trend", "trigger_side"):
    ISOLATION_BIAS_SOURCE = "nifty_trend"

ISOLATION_MODE_CUTOFF_HOUR = int(os.getenv("ISOLATION_MODE_CUTOFF_HOUR", "10"))
ISOLATION_MODE_CUTOFF_MINUTE = int(os.getenv("ISOLATION_MODE_CUTOFF_MINUTE", "30"))
ISOLATION_MODE_PRICE_HIGH = float(os.getenv("ISOLATION_MODE_PRICE_HIGH", "250"))
ISOLATION_MODE_PRICE_LOW = float(os.getenv("ISOLATION_MODE_PRICE_LOW", "100"))

ISOLATION_SCAN_INTERVAL_SECONDS = int(
    os.getenv("ISOLATION_SCAN_INTERVAL_SECONDS", "30")
)
ISOLATION_OPTION_LTP_WAIT_SECONDS = int(
    os.getenv("ISOLATION_OPTION_LTP_WAIT_SECONDS", "5")
)

# Independent pivot calculation for only the active isolated/opposite option pair.
# This is separate from the Supertrend WebSocket interval configuration.
ISOLATED_PIVOT_ENABLED = os.getenv("ISOLATED_PIVOT_ENABLED", "true").strip().lower() == "true"
ISOLATED_PIVOT_INTERVALS = [
    item.strip().lower().removesuffix("m")
    for item in os.getenv("ISOLATED_PIVOT_INTERVALS", "1,15").split(",")
    if item.strip()
]
ISOLATED_PIVOT_INTERVALS = sorted({
    int(item) for item in ISOLATED_PIVOT_INTERVALS
    if item.isdigit() and int(item) in (1, 15)
} or {1, 15})

SUPERTREND_INTERVALS = [
    item.strip().lower() if item.strip().lower().endswith("m") else f"{item.strip()}m"
    for item in os.getenv("SUPERTREND_INTERVALS", "1m,15m").split(",")
    if item.strip()
]
if "1m" not in SUPERTREND_INTERVALS:
    raise ValueError("SUPERTREND_INTERVALS must include 1m")

# Reconnect backoff for isolated Supertrend WebSocket clients.
# Defaults apply even when these variables are absent from the deployment .env.
ISOLATED_WS_INITIAL_BACKOFF_SECONDS = max(
    1, int(os.getenv("ISOLATED_WS_INITIAL_BACKOFF_SECONDS", "5"))
)
ISOLATED_WS_MAX_BACKOFF_SECONDS = max(
    ISOLATED_WS_INITIAL_BACKOFF_SECONDS,
    int(os.getenv("ISOLATED_WS_MAX_BACKOFF_SECONDS", "30"))
)

# Scan-window bounds. The start reads ISOLATION_SCAN_START_* first so a
# deployment can delay the scan start (e.g. until 09:18, when OR levels
# are actually ready) without moving MARKET_OPEN_*. Falls back to
# MARKET_OPEN_* when ISOLATION_SCAN_START_* is not set, preserving the
# original behaviour. See module docstring.
ISOLATION_SCAN_START_HOUR = int(
    os.getenv(
        "ISOLATION_SCAN_START_HOUR",
        os.getenv("MARKET_OPEN_HOUR", "9"),
    )
)
ISOLATION_SCAN_START_MINUTE = int(
    os.getenv(
        "ISOLATION_SCAN_START_MINUTE",
        os.getenv("MARKET_OPEN_MINUTE", "15"),
    )
)
ISOLATION_SCAN_END_HOUR = int(os.getenv("ISOLATION_SCAN_END_HOUR", "15"))
ISOLATION_SCAN_END_MINUTE = int(os.getenv("ISOLATION_SCAN_END_MINUTE", "40"))

# ---------------------------------------------------------------------------
# NIFTY option search
# ---------------------------------------------------------------------------
NIFTY_STRIKE_STEP = int(os.getenv("NIFTY_STRIKE_STEP", "50"))
NIFTY_SEARCH_EXCHANGE = os.getenv("NIFTY_SEARCH_EXCHANGE", "NSE")
NIFTY_SEARCH_SEGMENT = os.getenv("NIFTY_SEARCH_SEGMENT", "FO")

# Primary expiry keyword. Tried first; on empty result, the search
# service falls back to concrete Thursday dates and ``current_month``.
# See module docstring ("NIFTY_SEARCH_EXPIRY") and
# ``InstrumentSearchService._expiry_candidates``.
NIFTY_SEARCH_EXPIRY = os.getenv("NIFTY_SEARCH_EXPIRY", "current_week")  # legacy manual-search default
NSE_TRADING_HOLIDAYS = [
    item.strip()
    for item in os.getenv(
        "NSE_TRADING_HOLIDAYS",
        "2026-01-15,2026-01-26,2026-03-03,2026-03-26,2026-03-31,"
        "2026-04-03,2026-04-14,2026-05-01,2026-05-28,2026-06-26,"
        "2026-09-14,2026-10-02,2026-10-20,2026-11-10,2026-11-24,2026-12-25",
    ).split(",")
    if item.strip()
]

# Legacy: previously toggled whether the search used server-side
# ``atm_offset`` instead of an explicit strike. No longer consulted by
# any code path in this project. Kept for backward compatibility with
# external scripts that may import it.
NIFTY_SEARCH_USE_ATM_OFFSET = (
    os.getenv("NIFTY_SEARCH_USE_ATM_OFFSET", "false").strip().lower() == "true"
)

# ---------------------------------------------------------------------------
# NIFTY trend (EMA based)
# ---------------------------------------------------------------------------
NIFTY_TREND_MA_PERIOD = int(os.getenv("NIFTY_TREND_MA_PERIOD", "20"))
NIFTY_TREND_SLOPE_LOOKBACK = int(
    os.getenv("NIFTY_TREND_SLOPE_LOOKBACK", "5")
)
NIFTY_TREND_NEUTRAL_FALLBACK = (
    os.getenv("NIFTY_TREND_NEUTRAL_FALLBACK", "CE").strip().upper()
)
if NIFTY_TREND_NEUTRAL_FALLBACK not in ("CE", "PE"):
    NIFTY_TREND_NEUTRAL_FALLBACK = "CE"

# ---------------------------------------------------------------------------
# OR levels (Opening Range)
# ---------------------------------------------------------------------------
OR_FETCH_UNIT = os.getenv("OR_FETCH_UNIT", "minutes")
OR_FETCH_INTERVAL = os.getenv("OR_FETCH_INTERVAL", "1")
OR_AUTO_COMPUTE_ON_STARTUP = (
    os.getenv("OR_AUTO_COMPUTE_ON_STARTUP", "true").strip().lower() == "true"
)

OR_LEVELS_LOCAL_PATH = os.getenv(
    "OR_LEVELS_LOCAL_PATH", "data/or_levels.json"
)

# ---------------------------------------------------------------------------
# Startup backfill
#
# Window bounds default to Mon–Fri 09:15–23:59 IST. The late end-time is
# deliberate: a process that crashes mid-session and is restarted in the
# evening can still reconstruct the missed isolation record for the day.
# ---------------------------------------------------------------------------
BACKFILL_ENABLED = (
    os.getenv("BACKFILL_ENABLED", "true").strip().lower() == "true"
)
BACKFILL_WINDOW_START_HOUR = int(
    os.getenv("BACKFILL_WINDOW_START_HOUR", "9")
)
BACKFILL_WINDOW_START_MINUTE = int(
    os.getenv("BACKFILL_WINDOW_START_MINUTE", "15")
)
BACKFILL_WINDOW_END_HOUR = int(os.getenv("BACKFILL_WINDOW_END_HOUR", "23"))
BACKFILL_WINDOW_END_MINUTE = int(
    os.getenv("BACKFILL_WINDOW_END_MINUTE", "59")
)

# ---------------------------------------------------------------------------
# Deferred startup gate
#
# When TEST_FLAG=false and the process starts before the cutoff, go
# fully idle until the cutoff, then run the startup sequence
# (daily refresh → backfill) via the scheduler.
#
# When TEST_FLAG=true, run the startup sequence immediately regardless
# of the current time.
#
# DEFERRED_STARTUP_MINUTE defaults to 18 — see module docstring
# ("DEFERRED_STARTUP_MINUTE") for why values < 17 are unsafe.
# ---------------------------------------------------------------------------
TEST_FLAG = (
    os.getenv("TEST_FLAG", "false").strip().lower() == "true"
)

DEFERRED_STARTUP_HOUR = int(os.getenv("DEFERRED_STARTUP_HOUR", "9"))
DEFERRED_STARTUP_MINUTE = int(os.getenv("DEFERRED_STARTUP_MINUTE", "18"))

# ---------------------------------------------------------------------------
# Market feed
# ---------------------------------------------------------------------------
FEED_MODE = os.getenv("FEED_MODE", "full").strip().lower()
VALID_FEED_MODES = ("ltpc", "full", "full_d30", "option_greeks")
LOG_RAW_FEED = (
    os.getenv("LOG_RAW_FEED", "false").strip().lower() == "true"
)
FEED_HEALTH_INTERVAL_SECONDS = int(
    os.getenv("FEED_HEALTH_INTERVAL_SECONDS", "300")
)
FEED_STALE_AFTER_SECONDS = int(
    os.getenv("FEED_STALE_AFTER_SECONDS", "120")
)

# ---------------------------------------------------------------------------
# Market session + scheduling (IST)
# ---------------------------------------------------------------------------
TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata")

MARKET_OPEN_HOUR = int(os.getenv("MARKET_OPEN_HOUR", "9"))
MARKET_OPEN_MINUTE = int(os.getenv("MARKET_OPEN_MINUTE", "15"))
MARKET_CLOSE_HOUR = int(os.getenv("MARKET_CLOSE_HOUR", "15"))
MARKET_CLOSE_MINUTE = int(os.getenv("MARKET_CLOSE_MINUTE", "40"))

DAILY_REFRESH_HOUR = int(os.getenv("DAILY_REFRESH_HOUR", "9"))
DAILY_REFRESH_MINUTE = int(os.getenv("DAILY_REFRESH_MINUTE", "0"))
PIVOT_CHECK_HOUR = int(os.getenv("PIVOT_CHECK_HOUR", "9"))
PIVOT_CHECK_MINUTE = int(os.getenv("PIVOT_CHECK_MINUTE", "18"))
DISCONNECT_HOUR = int(os.getenv("DISCONNECT_HOUR", "15"))
DISCONNECT_MINUTE = int(os.getenv("DISCONNECT_MINUTE", "45"))

# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
API_HOST = os.getenv("API_HOST", "0.0.0.0")
API_PORT = int(os.getenv("API_PORT", "8001"))

# ---------------------------------------------------------------------------
# Daily MEGA data backup
# ---------------------------------------------------------------------------
DAILY_DATA_BACKUP_ENABLED = (
    os.getenv("DAILY_DATA_BACKUP_ENABLED", "true").strip().lower() == "true"
)
DAILY_DATA_BACKUP_DIR = os.getenv("DAILY_DATA_BACKUP_DIR", "./backups")
DAILY_DATA_BACKUP_HOUR = int(os.getenv("DAILY_DATA_BACKUP_HOUR", "16"))
DAILY_DATA_BACKUP_MINUTE = int(os.getenv("DAILY_DATA_BACKUP_MINUTE", "5"))
DAILY_DATA_BACKUP_DAYS = os.getenv("DAILY_DATA_BACKUP_DAYS", "mon-fri").strip()
DAILY_DATA_BACKUP_COLLECTION = os.getenv(
    "DAILY_DATA_BACKUP_COLLECTION", "daily_data_backup_state"
)
DAILY_DATA_BACKUP_CLEANUP_ENABLED = (
    os.getenv("DAILY_DATA_BACKUP_CLEANUP_ENABLED", "true").strip().lower() == "true"
)
MEGA_ENABLED = os.getenv("MEGA_ENABLED", "true").strip().lower() == "true"
MEGA_EMAIL = os.getenv("MEGA_EMAIL", "").strip()
MEGA_PASSWORD = os.getenv("MEGA_PASSWORD", "").strip()
MEGA_BACKUP_ROOT = os.getenv("MEGA_BACKUP_ROOT", "isolation_app").strip().strip("/")



# ---------------------------------------------------------------------------
# Daily time-window Supertrend scan (separate from WebSocket signal plans)
# ---------------------------------------------------------------------------
TIME_WINDOW_SUPERTREND_ENABLED = (
    os.getenv("TIME_WINDOW_SUPERTREND_ENABLED", "true").strip().lower() == "true"
)
TIME_WINDOW_SUPERTREND_START_HOUR = int(os.getenv("TIME_WINDOW_SUPERTREND_START_HOUR", "15"))
TIME_WINDOW_SUPERTREND_START_MINUTE = int(os.getenv("TIME_WINDOW_SUPERTREND_START_MINUTE", "0"))
TIME_WINDOW_SUPERTREND_END_HOUR = int(os.getenv("TIME_WINDOW_SUPERTREND_END_HOUR", "15"))
TIME_WINDOW_SUPERTREND_END_MINUTE = int(os.getenv("TIME_WINDOW_SUPERTREND_END_MINUTE", "38"))
TIME_WINDOW_SUPERTREND_SCAN_SECOND = int(os.getenv("TIME_WINDOW_SUPERTREND_SCAN_SECOND", "10"))
TIME_WINDOW_SUPERTREND_CANDLE_GRACE_SECONDS = int(
    os.getenv("TIME_WINDOW_SUPERTREND_CANDLE_GRACE_SECONDS", "5")
)
TIME_WINDOW_SUPERTREND_HISTORY_DAYS = max(
    1, int(os.getenv("TIME_WINDOW_SUPERTREND_HISTORY_DAYS", "12"))
)
TIME_WINDOW_SUPERTREND_HISTORY_BATCH_DAYS = max(
    1, int(os.getenv("TIME_WINDOW_SUPERTREND_HISTORY_BATCH_DAYS", "3"))
)
_TIME_WINDOW_INTERVALS = [
    item.strip().lower().removesuffix("m")
    for item in os.getenv("TIME_WINDOW_SUPERTREND_INTERVALS", "1m").split(",")
    if item.strip()
]
TIME_WINDOW_SUPERTREND_INTERVALS = sorted(
    {f"{int(item)}m" for item in _TIME_WINDOW_INTERVALS
     if item.isdigit() and 1 <= int(item) <= 60},
    key=lambda item: int(item.removesuffix("m")),
)
if not TIME_WINDOW_SUPERTREND_INTERVALS:
    TIME_WINDOW_SUPERTREND_INTERVALS = ["1m"]
TIME_WINDOW_SUPERTREND_ATR_PERIOD = max(
    1, int(os.getenv("TIME_WINDOW_SUPERTREND_ATR_PERIOD", "10"))
)
TIME_WINDOW_SUPERTREND_MULTIPLIER = max(
    0.1, float(os.getenv("TIME_WINDOW_SUPERTREND_MULTIPLIER", "3.0"))
)
TIME_WINDOW_SUPERTREND_USE_ATR = (
    os.getenv("TIME_WINDOW_SUPERTREND_USE_ATR", "true").strip().lower() == "true"
)
TIME_WINDOW_SUPERTREND_MAX_NOTIFICATION_ATTEMPTS = max(
    1, int(os.getenv("TIME_WINDOW_SUPERTREND_MAX_NOTIFICATION_ATTEMPTS", "5"))
)
TIME_WINDOW_SUPERTREND_NOTIFICATION_RETRY_MINUTES = max(
    0, int(os.getenv("TIME_WINDOW_SUPERTREND_NOTIFICATION_RETRY_MINUTES", "5"))
)
TIME_WINDOW_SUPERTREND_DATA_DIR = os.getenv(
    "TIME_WINDOW_SUPERTREND_DATA_DIR", "data/time_window_supertrend"
)

SANDBOX_BASE_URL = os.getenv("SANDBOX_BASE_URL", None)
SANDBOX_API_KEY = os.getenv("SANDBOX_API_KEY", None)
SANDBOX_ORDERS_ENABLED = (
    os.getenv("SANDBOX_ORDERS_ENABLED", "false").strip().lower() == "true"
)
ISOLATED_DATA_DIR = os.getenv("ISOLATED_DATA_DIR", "data/isolated")

# Scheduled option-chain analysis (per-underlying JSON history).
OPTION_CHAIN_ANALYSIS_ENABLED = os.getenv("OPTION_CHAIN_ANALYSIS_ENABLED", "true").strip().lower() == "true"
_option_chain_interval = max(1, min(60, int(os.getenv("OPTION_CHAIN_ANALYSIS_INTERVAL_SECONDS", "60"))))
# Cron seconds are aligned to the minute; accept only intervals that divide 60.
OPTION_CHAIN_ANALYSIS_INTERVAL_SECONDS = (
    _option_chain_interval if 60 % _option_chain_interval == 0 else 60
)
OPTION_CHAIN_ANALYSIS_STRIKE_RANGE = max(1, int(os.getenv("OPTION_CHAIN_ANALYSIS_STRIKE_RANGE", "1000")))
OPTION_CHAIN_ANALYSIS_DATA_DIR = os.getenv("OPTION_CHAIN_ANALYSIS_DATA_DIR", "data/option_chain_analys")
OPTION_CHAIN_ANALYSIS_END_HOUR = int(os.getenv("OPTION_CHAIN_ANALYSIS_END_HOUR", "15"))
OPTION_CHAIN_ANALYSIS_END_MINUTE = int(os.getenv("OPTION_CHAIN_ANALYSIS_END_MINUTE", "40"))
_option_chain_analysis_keys = [
    value.strip() for value in os.getenv(
        "OPTION_CHAIN_ANALYSIS_INSTRUMENTS", "NSE_INDEX|Nifty 50"
    ).split(",") if value.strip()
]
OPTION_CHAIN_ANALYSIS_INSTRUMENTS = ["NSE_INDEX|Nifty 50"] + [
    key for key in _option_chain_analysis_keys if key != "NSE_INDEX|Nifty 50"
]
