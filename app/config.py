# app/config.py

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo
from datetime import time as dtime

from app.utils.time_utils import market_session

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}

def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc

def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc

# ---------- Strategy index priority (env-overridable) ----------
_DEFAULT_STRATEGY_INDEX_PRIORITY: dict[str, int] = {
    "NIFTY": 1,
    "BANKNIFTY": 2,
    "MIDCPNIFTY": 3,
    "SENSEX": 4,
}

def _load_strategy_index_priority() -> dict[str, int]:
    result: dict[str, int] = {}
    for name, default in _DEFAULT_STRATEGY_INDEX_PRIORITY.items():
        env_key = f"STRATEGY_INDEX_PRIORITY_{name}"
        result[name] = _int(env_key, default)
    return result

STRATEGY_INDEX_PRIORITY: dict[str, int] = _load_strategy_index_priority()

# ---------- Canonical 4-index catalog ----------
INDEX_METADATA: dict[str, dict[str, Any]] = {
    "NSE_INDEX|Nifty 50": {
        "instrument_key": "NSE_INDEX|Nifty 50",
        "canonical": "NIFTY",
        "folder": "nifty",
        "trading_symbol": "NIFTY",
        "underlying": "NIFTY",
        "strike_price": None,
        "strike_type": "INDEX",
        "expiry": None,
        "priority": int(STRATEGY_INDEX_PRIORITY.get("NIFTY", 1)),
    },
    "NSE_INDEX|Nifty Bank": {
        "instrument_key": "NSE_INDEX|Nifty Bank",
        "canonical": "BANKNIFTY",
        "folder": "banknifty",
        "trading_symbol": "BANKNIFTY",
        "underlying": "NIFTY BANK",
        "strike_price": None,
        "strike_type": "INDEX",
        "expiry": None,
        "priority": int(STRATEGY_INDEX_PRIORITY.get("BANKNIFTY", 2)),
    },
    "NSE_INDEX|NIFTY MID SELECT": {
        "instrument_key": "NSE_INDEX|NIFTY MID SELECT",
        "canonical": "MIDCPNIFTY",
        "folder": "midcpnifty",
        "trading_symbol": "MIDCPNIFTY",
        "underlying": "NIFTY MID SELECT",
        "strike_price": None,
        "strike_type": "INDEX",
        "expiry": None,
        "priority": int(STRATEGY_INDEX_PRIORITY.get("MIDCPNIFTY", 3)),
    },
    "BSE_INDEX|SENSEX": {
        "instrument_key": "BSE_INDEX|SENSEX",
        "canonical": "SENSEX",
        "folder": "sensex",
        "trading_symbol": "SENSEX",
        "underlying": "SENSEX",
        "strike_price": None,
        "strike_type": "INDEX",
        "expiry": None,
        "priority": int(STRATEGY_INDEX_PRIORITY.get("SENSEX", 4)),
    },
}

@dataclass(frozen=True)
class Settings:
    # ---------- App ----------
    app_name: str = os.getenv("APP_NAME", "real_time_trading_signal")
    app_env: str = os.getenv("APP_ENV", "development")
    app_host: str = os.getenv("APP_HOST", "0.0.0.0")
    app_port: int = _int("APP_PORT", 8000)
    api_key: str = os.getenv("API_KEY", "")

    # ---------- MongoDB ----------
    mongo_url: str = os.getenv("MONGO_URL", "")
    mongo_database: str = os.getenv("MONGO_DATABASE", "UPSTOX_APP_V2")
    mongo_collection: str = os.getenv("MONGO_COLLECTION", "app_tokens")
    mongo_timeout_ms: int = _int("MONGO_TIMEOUT_MS", 5000)

    # ---------- Upstox official instrument master ----------
    instrument_master_url: str = os.getenv("INSTRUMENT_MASTER_URL", "https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz").strip()
    instrument_master_dir: Path = Path(os.getenv("INSTRUMENTS_DIR", "./data/instrument_keys"))
    instrument_master_timeout_seconds: float = _float("INSTRUMENT_MASTER_TIMEOUT_SECONDS", 60.0)
    instrument_master_max_download_mb: int = _int("INSTRUMENT_MASTER_MAX_DOWNLOAD_MB", 512)
    instrument_master_max_expanded_mb: int = _int("INSTRUMENT_MASTER_MAX_EXPANDED_MB", 2048)
    instrument_master_min_records: int = _int("INSTRUMENT_MASTER_MIN_RECORDS", 100)
    refresh_retries: int = _int("REFRESH_RETRIES", 3)
    retry_backoff_seconds: float = _float("RETRY_BACKOFF_SECONDS", 1.0)

    # ---------- Central exchange market session ----------
    market_timezone: str = os.getenv("MARKET_TIMEZONE", "Asia/Kolkata").strip()
    market_start_time: str = os.getenv("MARKET_START_TIME", "09:15").strip()
    market_end_time: str = os.getenv("MARKET_END_TIME", "15:30").strip()

    # ---------- Scheduler ----------
    scheduler_enabled: bool = _bool("SCHEDULER_ENABLED", True)
    schedule_timezone: str = os.getenv("SCHEDULE_TIMEZONE", "Asia/Kolkata")
    schedule_hour: int = _int("SCHEDULE_HOUR", 9)
    schedule_minute: int = _int("SCHEDULE_MINUTE", 0)
    schedule_weekdays: str = os.getenv("SCHEDULE_WEEKDAYS", "mon-fri")
    refresh_on_startup: bool = _bool("REFRESH_ON_STARTUP", True)

    # ---------- NSE NIFTY 09:15 reference-candle option chain ----------
    option_chain_enabled: bool = _bool("OPTION_CHAIN_ENABLED", True)
    # Fixed instrument: ignore any legacy GIFT NIFTY .env override.
    option_chain_reference_instrument_key: str = "NSE_INDEX|Nifty 50"
    option_chain_reference_candle_hour: int = _int("OPTION_CHAIN_REFERENCE_CANDLE_HOUR", 9)
    option_chain_reference_candle_minute: int = _int("OPTION_CHAIN_REFERENCE_CANDLE_MINUTE", 15)
    option_chain_selection_hour: int = _int("OPTION_CHAIN_SELECTION_HOUR", 9)
    option_chain_selection_minute: int = _int("OPTION_CHAIN_SELECTION_MINUTE", 17)
    option_chain_selection_second: int = _int("OPTION_CHAIN_SELECTION_SECOND", 10)
    option_chain_reference_retry_window_seconds: int = _int("OPTION_CHAIN_REFERENCE_RETRY_WINDOW_SECONDS", 60)
    option_chain_reference_retry_interval_seconds: int = _int("OPTION_CHAIN_REFERENCE_RETRY_INTERVAL_SECONDS", 5)
    option_chain_range_points: int = _int("OPTION_CHAIN_RANGE_POINTS", 1000)
    option_chain_max_workers: int = _int("OPTION_CHAIN_MAX_WORKERS", 5)
    option_chain_api_min_interval_seconds: float = _float("OPTION_CHAIN_API_MIN_INTERVAL_SECONDS", 0.10)
    option_chain_poll_seconds: int = _int("OPTION_CHAIN_POLL_SECONDS", 60)

    # ---------- Cleanup ----------
    cleanup_dirs: str = os.getenv("CLEANUP_DIRS", "")

    # ---------- Runtime state directories ----------
    pivot_levels_dir: Path = Path(os.getenv("PIVOT_LEVELS_DIR", "./data/pivot_levels"))
    supertrend_state_dir: Path = Path(os.getenv("SUPERTREND_STATE_DIR", "./data/supertrend"))
    xm_tradeedgepro_state_dir: Path = Path(os.getenv("XM_TRADEEDGEPRO_STATE_DIR", "./data/xm_tradeedgepro"))

    # ---------- Shared instrument catalog ----------
    instruments_catalog_file: Path = Path(
        os.getenv("INSTRUMENTS_DIR", "./data/instrument_keys")
    )

    # ---------- Missing-instrument metadata fallback ----------
    instrument_search_enabled: bool = _bool("INSTRUMENT_SEARCH_ENABLED", False)
    instrument_search_api_url: str = os.getenv("INSTRUMENT_SEARCH_API_URL", "").strip()
    instrument_search_api_key: str = os.getenv("INSTRUMENT_SEARCH_API_KEY", "").strip()
    instrument_search_timeout_seconds: float = _float("INSTRUMENT_SEARCH_TIMEOUT_SECONDS", 10.0)
    instrument_search_cache_ttl_seconds: int = _int("INSTRUMENT_SEARCH_CACHE_TTL_SECONDS", 3600)
    instrument_search_negative_cache_ttl_seconds: int = _int(
        "INSTRUMENT_SEARCH_NEGATIVE_CACHE_TTL_SECONDS", 60
    )

    # ---------- Job 5: Supertrend ----------
    supertrend_enabled: bool = _bool("SUPERTREND_ENABLED", True)
    supertrend_period: int = _int("SUPERTREND_PERIOD", 10)
    supertrend_multiplier: float = _float("SUPERTREND_MULTIPLIER", 3.0)
    supertrend_change_atr: bool = _bool("SUPERTREND_CHANGE_ATR", True)
    supertrend_source: str = os.getenv("SUPERTREND_SOURCE", "hl2").strip().lower()
    supertrend_stoploss_mode: str = os.getenv("SUPERTREND_STOPLOSS_MODE", "ATR").strip().lower()
    supertrend_stoploss_atr_multiplier: float = _float("SUPERTREND_STOPLOSS_ATR_MULTIPLIER", 1.5)
    supertrend_stoploss_percent: float = _float("SUPERTREND_STOPLOSS_PERCENT", 1.0)
    supertrend_stoploss_fixed_ticks: int = _int("SUPERTREND_STOPLOSS_FIXED_TICKS", 50)
    supertrend_tick_size: float = _float("SUPERTREND_TICK_SIZE", 0.05)
    supertrend_history_days: int = _int("SUPERTREND_HISTORY_DAYS", 10)
    # Comma-separated Upstox minute intervals. 1m keeps the legacy file/channel names.
    supertrend_intervals: str = os.getenv("SUPERTREND_INTERVALS", "1m,5m,15m,30m")
    supertrend_poll_seconds: int = _int("SUPERTREND_POLL_SECONDS", 60)
    supertrend_max_workers: int = _int("SUPERTREND_MAX_WORKERS", 3)
    supertrend_fetch_timeout_seconds: float = _float("SUPERTREND_FETCH_TIMEOUT_SECONDS", 30.0)

    # ---------- Pivot levels ----------
    levels_fetch_timeout_seconds: float = _float("LEVELS_FETCH_TIMEOUT_SECONDS", 30.0)
    levels_enabled: bool = _bool("LEVELS_ENABLED", True)
    levels_compute_hour: int = _int("LEVELS_COMPUTE_HOUR", 9)
    levels_compute_minute: int = _int("LEVELS_COMPUTE_MINUTE", 17)
    levels_startup_window_start_hour: int = _int("LEVELS_STARTUP_WINDOW_START_HOUR", 9)
    levels_startup_window_start_minute: int = _int("LEVELS_STARTUP_WINDOW_START_MINUTE", 17)
    levels_startup_window_end_hour: int = _int("LEVELS_STARTUP_WINDOW_END_HOUR", 23)
    levels_startup_window_end_minute: int = _int("LEVELS_STARTUP_WINDOW_END_MINUTE", 59)
    levels_first_candle_hour: int = _int("LEVELS_FIRST_CANDLE_HOUR", 9)
    levels_first_candle_minute: int = _int("LEVELS_FIRST_CANDLE_MINUTE", 15)
    levels_first_candle_window_minutes: int = _int("LEVELS_FIRST_CANDLE_WINDOW_MINUTES", 1)

    # --- Job 3 — post-compute: batch retries + MongoDB persistence ---
    levels_scheduled_retries: int = _int("LEVELS_SCHEDULED_RETRIES", 3)
    levels_scheduled_retry_gap_seconds: float = _float(
        "LEVELS_SCHEDULED_RETRY_GAP_SECONDS", 60.0
    )
    levels_project_info_collection: str = os.getenv(
        "LEVELS_PROJECT_INFO_COLLECTION", "project_info"
    )
    levels_project_info_document_id: str = os.getenv(
        "LEVELS_PROJECT_INFO_DOCUMENT_ID", "pivot_levels"
    )

    # ---------- Job 6: XM-TradeEdgePro ----------
    xm_tradeedgepro_enabled: bool = _bool("XM_TRADEEDGEPRO_ENABLED", True)
    xm_tradeedgepro_warmup_days: int = _int("XM_TRADEEDGEPRO_WARMUP_DAYS", 15)
    xm_tradeedgepro_poll_seconds: int = _int("XM_TRADEEDGEPRO_POLL_SECONDS", 15)
    xm_tradeedgepro_max_workers: int = _int("XM_TRADEEDGEPRO_MAX_WORKERS", 3)
    xm_tradeedgepro_max_instruments_per_connection: int = _int("XM_TRADEEDGEPRO_MAX_INSTRUMENTS_PER_CONNECTION", 50)
    xm_tradeedgepro_max_batch_size: int = _int("XM_TRADEEDGEPRO_MAX_BATCH_SIZE", 100)
    xm_tradeedgepro_fetch_timeout_seconds: float = _float("XM_TRADEEDGEPRO_FETCH_TIMEOUT_SECONDS", 30.0)
    xm_tradeedgepro_option_cli_executable: str = os.getenv("XM_TRADEEDGEPRO_OPTION_CLI_EXECUTABLE", "algoai").strip()
    xm_tradeedgepro_option_cli_cwd: str = os.getenv("XM_TRADEEDGEPRO_OPTION_CLI_CWD", "").strip()
    xm_tradeedgepro_option_cli_timeout_seconds: float = _float("XM_TRADEEDGEPRO_OPTION_CLI_TIMEOUT_SECONDS", 60.0)

    # ---------- Daily MEGA data backup ----------
    mega_backup_enabled: bool = _bool("MEGA_BACKUP_ENABLED", True)
    mega_email: str = os.getenv("MEGA_EMAIL", "").strip()
    mega_password: str = os.getenv("MEGA_PASSWORD", "")
    mega_backup_folder: str = os.getenv("MEGA_BACKUP_FOLDER", "ema_project").strip().strip("/")
    mega_backup_staging_dir: Path = Path(os.getenv("MEGA_BACKUP_STAGING_DIR", "./backups/mega"))
    mega_backup_hour: int = _int("MEGA_BACKUP_HOUR", 16)
    mega_backup_minute: int = _int("MEGA_BACKUP_MINUTE", 5)
    mega_backup_weekdays: str = os.getenv("MEGA_BACKUP_WEEKDAYS", "mon-fri").strip()
    mega_backup_retention: int = _int("MEGA_BACKUP_RETENTION", 10)
    mega_backup_collection: str = os.getenv("MEGA_BACKUP_COLLECTION", "daily_data_backup_state").strip()

    # ---------- Logging ----------
    verbose_logging: bool = _bool("VERBOSE_LOGGING", False)
    logs_dir: Path = Path(os.getenv("LOGS_DIR", "./logs"))

    # ---------- Telegram notifications ----------
    telegram_enabled: bool = _bool("TELEGRAM_ENABLED", False)
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")

    def __post_init__(self) -> None:
        if self.app_port < 1 or self.app_port > 65535:
            raise ValueError("APP_PORT must be between 1 and 65535")
        if not self.mongo_database or not self.mongo_collection:
            raise ValueError("MONGO_DATABASE and MONGO_COLLECTION are required")
        if not self.instrument_master_url.startswith("https://"):
            raise ValueError("INSTRUMENT_MASTER_URL must use HTTPS")
        if self.instrument_master_timeout_seconds <= 0:
            raise ValueError("INSTRUMENT_MASTER_TIMEOUT_SECONDS must be > 0")
        if self.instrument_master_max_download_mb <= 0:
            raise ValueError("INSTRUMENT_MASTER_MAX_DOWNLOAD_MB must be > 0")
        if self.instrument_master_max_expanded_mb <= 0:
            raise ValueError("INSTRUMENT_MASTER_MAX_EXPANDED_MB must be > 0")
        if self.instrument_master_min_records < 1:
            raise ValueError("INSTRUMENT_MASTER_MIN_RECORDS must be >= 1")
        if self.refresh_retries < 1:
            raise ValueError("REFRESH_RETRIES must be >= 1")
        if self.retry_backoff_seconds < 0:
            raise ValueError("RETRY_BACKOFF_SECONDS must be >= 0")
        if self.xm_tradeedgepro_max_batch_size < 1:
            raise ValueError("XM_TRADEEDGEPRO_MAX_BATCH_SIZE must be >= 1")
        if self.schedule_hour not in range(24) or self.schedule_minute not in range(60):
            raise ValueError("Invalid schedule hour/minute")
        if self.mega_backup_hour not in range(24) or self.mega_backup_minute not in range(60):
            raise ValueError("Invalid MEGA_BACKUP_HOUR/MINUTE")
        if self.mega_backup_retention < 1:
            raise ValueError("MEGA_BACKUP_RETENTION must be >= 1")
        if not self.mega_backup_folder or not self.mega_backup_collection:
            raise ValueError("MEGA_BACKUP_FOLDER and MEGA_BACKUP_COLLECTION must be non-empty")
        if not self.mega_backup_weekdays:
            raise ValueError("MEGA_BACKUP_WEEKDAYS must be non-empty")
        if self.mega_backup_enabled and bool(self.mega_email) != bool(self.mega_password):
            raise ValueError("MEGA_EMAIL and MEGA_PASSWORD must both be configured together")
        try:
            ZoneInfo(self.market_timezone)
        except Exception as exc:
            raise ValueError("MARKET_TIMEZONE must be a valid IANA timezone") from exc
        market_start, market_end = market_session(self)
        if market_start >= market_end:
            raise ValueError("MARKET_START_TIME must be earlier than MARKET_END_TIME")
        if self.instrument_search_timeout_seconds <= 0:
            raise ValueError("INSTRUMENT_SEARCH_TIMEOUT_SECONDS must be > 0")
        if self.instrument_search_cache_ttl_seconds < 1:
            raise ValueError("INSTRUMENT_SEARCH_CACHE_TTL_SECONDS must be >= 1")
        if self.instrument_search_negative_cache_ttl_seconds < 1:
            raise ValueError("INSTRUMENT_SEARCH_NEGATIVE_CACHE_TTL_SECONDS must be >= 1")
        if self.instrument_search_enabled and (
            not self.instrument_search_api_url or not self.instrument_search_api_key
        ):
            raise ValueError(
                "INSTRUMENT_SEARCH_ENABLED=true requires both "
                "INSTRUMENT_SEARCH_API_URL and INSTRUMENT_SEARCH_API_KEY"
            )

        if not self.option_chain_reference_instrument_key:
            raise ValueError("OPTION_CHAIN_REFERENCE_INSTRUMENT_KEY must be non-empty")
        if self.option_chain_range_points < 50:
            raise ValueError("OPTION_CHAIN_RANGE_POINTS must be >= 50")
        if self.option_chain_max_workers < 1:
            raise ValueError("OPTION_CHAIN_MAX_WORKERS must be >= 1")
        if (not math.isfinite(self.option_chain_api_min_interval_seconds)
                or self.option_chain_api_min_interval_seconds < 0):
            raise ValueError("OPTION_CHAIN_API_MIN_INTERVAL_SECONDS must be a finite number >= 0")
        if self.option_chain_poll_seconds < 30:
            raise ValueError("OPTION_CHAIN_POLL_SECONDS must be >= 30")
        for name, value, upper in (
            ("OPTION_CHAIN_REFERENCE_CANDLE_HOUR", self.option_chain_reference_candle_hour, 24),
            ("OPTION_CHAIN_SELECTION_HOUR", self.option_chain_selection_hour, 24),
            ("OPTION_CHAIN_REFERENCE_CANDLE_MINUTE", self.option_chain_reference_candle_minute, 60),
            ("OPTION_CHAIN_SELECTION_MINUTE", self.option_chain_selection_minute, 60),
            ("OPTION_CHAIN_SELECTION_SECOND", self.option_chain_selection_second, 60),
        ):
            if not 0 <= value < upper:
                raise ValueError(f"{name} must be between 0 and {upper - 1}")
        if self.option_chain_reference_retry_window_seconds < 0:
            raise ValueError("OPTION_CHAIN_REFERENCE_RETRY_WINDOW_SECONDS must be >= 0")
        if self.option_chain_reference_retry_interval_seconds < 1:
            raise ValueError("OPTION_CHAIN_REFERENCE_RETRY_INTERVAL_SECONDS must be >= 1")
        reference_start = dtime(self.option_chain_reference_candle_hour, self.option_chain_reference_candle_minute)
        selection_clock = dtime(self.option_chain_selection_hour, self.option_chain_selection_minute, self.option_chain_selection_second)
        if selection_clock <= reference_start:
            raise ValueError("Option-chain selection time must be after the reference candle start")
        levels_compute = dtime(self.levels_compute_hour, self.levels_compute_minute)
        if not market_start < levels_compute < market_end:
            raise ValueError("LEVELS_COMPUTE_HOUR/MINUTE must fall inside the configured market session")

        # Job 5 (Supertrend)
        if self.supertrend_period < 1:
            raise ValueError("SUPERTREND_PERIOD must be >= 1")
        if self.supertrend_multiplier <= 0:
            raise ValueError("SUPERTREND_MULTIPLIER must be > 0")
        if self.supertrend_source not in {"hl2", "close", "hlc3", "ohlc4"}:
            raise ValueError("SUPERTREND_SOURCE must be one of hl2, close, hlc3, ohlc4")
        if self.supertrend_stoploss_mode not in {"atr", "percent", "fixed ticks", "fixed_ticks", "supertrend line", "supertrend_line"}:
            raise ValueError("SUPERTREND_STOPLOSS_MODE must be ATR, Percent, Fixed Ticks, or Supertrend Line")
        if not math.isfinite(self.supertrend_stoploss_atr_multiplier) or self.supertrend_stoploss_atr_multiplier <= 0:
            raise ValueError("SUPERTREND_STOPLOSS_ATR_MULTIPLIER must be finite and > 0")
        if not math.isfinite(self.supertrend_stoploss_percent) or self.supertrend_stoploss_percent <= 0:
            raise ValueError("SUPERTREND_STOPLOSS_PERCENT must be finite and > 0")
        if self.supertrend_stoploss_fixed_ticks < 1:
            raise ValueError("SUPERTREND_STOPLOSS_FIXED_TICKS must be >= 1")
        if not math.isfinite(self.supertrend_tick_size) or self.supertrend_tick_size <= 0:
            raise ValueError("SUPERTREND_TICK_SIZE must be finite and > 0")
        if self.supertrend_history_days < 1:
            raise ValueError("SUPERTREND_HISTORY_DAYS must be >= 1")
        supported_supertrend_intervals = {1, 2, 3, 5, 10, 15, 30}
        parsed_intervals = self.supertrend_intervals_list
        if not parsed_intervals or "1m" not in parsed_intervals:
            raise ValueError("SUPERTREND_INTERVALS must include 1m")
        for interval in parsed_intervals:
            minutes = int(interval[:-1])
            if minutes not in supported_supertrend_intervals:
                raise ValueError(
                    f"Unsupported Supertrend interval {interval!r}; supported: "
                    "1m, 2m, 3m, 5m, 10m, 15m, 30m"
                )
        if self.supertrend_poll_seconds < 5:
            raise ValueError("SUPERTREND_POLL_SECONDS must be >= 5")
        if self.supertrend_max_workers < 1:
            raise ValueError("SUPERTREND_MAX_WORKERS must be >= 1")
        if self.supertrend_fetch_timeout_seconds <= 0:
            raise ValueError("SUPERTREND_FETCH_TIMEOUT_SECONDS must be > 0")
        # Job 6 (XM-TradeEdgePro)
        if self.xm_tradeedgepro_warmup_days < 1:
            raise ValueError("XM_TRADEEDGEPRO_WARMUP_DAYS must be >= 1")
        if self.xm_tradeedgepro_poll_seconds < 5:
            raise ValueError("XM_TRADEEDGEPRO_POLL_SECONDS must be >= 5")
        if self.xm_tradeedgepro_max_workers < 1:
            raise ValueError("XM_TRADEEDGEPRO_MAX_WORKERS must be >= 1")
        if self.xm_tradeedgepro_max_instruments_per_connection < 1:
            raise ValueError("XM_TRADEEDGEPRO_MAX_INSTRUMENTS_PER_CONNECTION must be >= 1")
        if self.xm_tradeedgepro_fetch_timeout_seconds <= 0:
            raise ValueError("XM_TRADEEDGEPRO_FETCH_TIMEOUT_SECONDS must be > 0")
        if self.xm_tradeedgepro_option_cli_timeout_seconds <= 0:
            raise ValueError("XM_TRADEEDGEPRO_OPTION_CLI_TIMEOUT_SECONDS must be > 0")

        if not (0 <= self.levels_compute_hour < 24 and 0 <= self.levels_compute_minute < 60):
            raise ValueError("Invalid LEVELS_COMPUTE_HOUR/MINUTE")
        if not (
            0 <= self.levels_startup_window_start_hour < 24
            and 0 <= self.levels_startup_window_start_minute < 60
        ):
            raise ValueError("Invalid LEVELS_STARTUP_WINDOW_START_HOUR/MINUTE")
        if not (
            0 <= self.levels_startup_window_end_hour < 24
            and 0 <= self.levels_startup_window_end_minute < 60
        ):
            raise ValueError("Invalid LEVELS_STARTUP_WINDOW_END_HOUR/MINUTE")
        if not (
            0 <= self.levels_first_candle_hour < 24
            and 0 <= self.levels_first_candle_minute < 60
        ):
            raise ValueError("Invalid LEVELS_FIRST_CANDLE_HOUR/MINUTE")
        if self.levels_fetch_timeout_seconds <= 0:
            raise ValueError("LEVELS_FETCH_TIMEOUT_SECONDS must be > 0")
        if self.levels_first_candle_window_minutes < 1:
            raise ValueError("LEVELS_FIRST_CANDLE_WINDOW_MINUTES must be >= 1")

        if self.levels_scheduled_retries < 0:
            raise ValueError("LEVELS_SCHEDULED_RETRIES must be >= 0")
        if self.levels_scheduled_retry_gap_seconds <= 0:
            raise ValueError("LEVELS_SCHEDULED_RETRY_GAP_SECONDS must be > 0")
        if not self.levels_project_info_collection:
            raise ValueError("LEVELS_PROJECT_INFO_COLLECTION must be non-empty")
        if not self.levels_project_info_document_id:
            raise ValueError("LEVELS_PROJECT_INFO_DOCUMENT_ID must be non-empty")

    # ---------- Path helpers ----------
    @property
    def pivot_levels_path(self) -> Path:
        return self._resolve(self.pivot_levels_dir)

    @property
    def supertrend_state_path(self) -> Path:
        return self._resolve(self.supertrend_state_dir)

    @property
    def xm_tradeedgepro_state_path(self) -> Path:
        return self._resolve(self.xm_tradeedgepro_state_dir)

    @property
    def instruments_file(self) -> Path:
        return self._resolve(self.instruments_catalog_file)

    @property
    def logs_path(self) -> Path:
        return self._resolve(self.logs_dir)

    @property
    def supertrend_intervals_list(self) -> list[str]:
        """Normalized, de-duplicated intervals such as [1m, 5m, 15m, 30m]."""
        result: list[str] = []
        for raw in (self.supertrend_intervals or "").split(","):
            value = raw.strip().lower()
            if not value:
                continue
            if value.endswith("m"):
                value = value[:-1]
            if not value.isdigit() or int(value) < 1:
                raise ValueError(f"Invalid SUPERTREND_INTERVALS entry: {raw!r}")
            normalized = f"{int(value)}m"
            if normalized not in result:
                result.append(normalized)
        return result

    @property
    def cleanup_dirs_list(self) -> list[Path]:
        raw = (self.cleanup_dirs or "").strip()
        if not raw:
            return []
        paths: list[Path] = []
        for item in raw.split(","):
            item = item.strip()
            if not item:
                continue
            candidate = Path(item)
            if not candidate.is_absolute():
                candidate = PROJECT_ROOT / candidate
            # Normalize "." and ".." without resolving symlinks; the cleanup
            # service must be able to detect and refuse configured symlink paths.
            paths.append(Path(os.path.abspath(candidate)))
        return paths

    @staticmethod
    def _resolve(path: Path) -> Path:
        return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()

settings = Settings()