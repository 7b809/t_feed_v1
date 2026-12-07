"""Environment-backed application settings.

Database/token identifiers are intentionally not hardcoded. Configure them only
through the deployment environment or an untracked local .env file.
"""
import os
import json
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _parse_hhmm(value: str) -> tuple[int, int]:
    try:
        hour, minute = value.strip().split(":", 1)
        parsed = int(hour), int(minute)
        if not (0 <= parsed[0] <= 23 and 0 <= parsed[1] <= 59):
            raise ValueError
        return parsed
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid HH:MM time value: {value!r}") from exc


def _parse_moves(raw: str | None) -> list[float]:
    if not raw:
        return [-100.0, -50.0, 50.0, 100.0]
    return [float(item.strip()) for item in raw.split(",") if item.strip()]


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    instrument_key: str = os.getenv("INSTRUMENT_KEY", "NSE_INDEX|Nifty 50")
    strike_range: int = int(os.getenv("STRIKE_RANGE", "1000"))
    focus_window: int = int(os.getenv("FOCUS_WINDOW", "400"))
    interval_seconds: int = int(os.getenv("INTERVAL_SECONDS", "60"))
    agy_timeout_seconds: int = int(os.getenv("AGY_TIMEOUT_SECONDS", "35"))
    horizon_minutes: float = float(os.getenv("HORIZON_MINUTES", "30"))
    min_spot_move_for_agy: float = float(os.getenv("MIN_SPOT_MOVE_FOR_AGY", "6"))
    min_oi_change_pct_for_agy: float = float(os.getenv("MIN_OI_CHANGE_PCT_FOR_AGY", "2"))
    market_open: tuple[int, int] = _parse_hhmm(os.getenv("MARKET_OPEN_HHMM", "09:15"))
    market_close: tuple[int, int] = _parse_hhmm(os.getenv("MARKET_CLOSE_HHMM", "15:30"))
    enable_market_hours_gate: bool = _env_bool("ENABLE_MARKET_HOURS_GATE", True)
    upstox_api_version: str = os.getenv("UPSTOX_API_VERSION", "2.0")

    ws_api_token: str = os.getenv("WS_API_TOKEN", "").strip()
    option_chain_background_enabled: bool = _env_bool("OPTION_CHAIN_BACKGROUND_ENABLED", True)
    option_chain_interval_seconds: int = int(os.getenv("OPTION_CHAIN_INTERVAL_SECONDS", str(int(os.getenv("INTERVAL_SECONDS", "60")))))
    ws_heartbeat_interval_seconds: int = int(os.getenv("WS_HEARTBEAT_INTERVAL_SECONDS", "15"))
    ws_client_timeout_seconds: int = int(os.getenv("WS_CLIENT_TIMEOUT_SECONDS", "60"))
    api_host: str = os.getenv("API_HOST", "0.0.0.0")
    api_port: int = int(os.getenv("API_PORT", "8003"))
    index_instrument_keys: dict[str, str] | None = None

    # Required deployment configuration: deliberately no embedded defaults.
    mongo_uri: str = os.getenv("MONGO_URI", "").strip()
    mongo_database: str = os.getenv("MONGO_DATABASE", "").strip()
    app_tokens_collection: str = os.getenv("APP_TOKENS_COLLECTION", "").strip()
    token_doc_id: str = os.getenv("TOKEN_DOC_ID", "").strip()
    token_field: str = os.getenv("TOKEN_FIELD", "").strip()

    mongo_server_selection_timeout_ms: int = int(
        os.getenv("MONGO_SERVER_SELECTION_TIMEOUT_MS", "10000")
    )
    log_level: str = os.getenv("LOG_LEVEL", "DEBUG").upper()
    log_console_level: str = os.getenv("LOG_CONSOLE_LEVEL", "INFO").upper()
    log_dir: str = os.getenv("LOG_DIR", "logs")
    spot_moves: list[float] | None = None

    def __post_init__(self) -> None:
        if self.spot_moves is None:
            object.__setattr__(self, "spot_moves", _parse_moves(os.getenv("SPOT_MOVES")))
        if self.interval_seconds <= 0:
            raise ValueError("INTERVAL_SECONDS must be greater than zero")
        if self.strike_range <= 0:
            raise ValueError("STRIKE_RANGE must be greater than zero")
        if self.option_chain_interval_seconds <= 0:
            raise ValueError("OPTION_CHAIN_INTERVAL_SECONDS must be greater than zero")
        if self.ws_heartbeat_interval_seconds <= 0 or self.ws_client_timeout_seconds <= 0:
            raise ValueError("WebSocket heartbeat and timeout settings must be greater than zero")
        raw_indexes = os.getenv("INDEX_INSTRUMENT_KEYS", "").strip()
        if raw_indexes:
            try:
                parsed = json.loads(raw_indexes)
            except json.JSONDecodeError as exc:
                raise ValueError("INDEX_INSTRUMENT_KEYS must be a JSON object") from exc
            if not isinstance(parsed, dict) or not parsed:
                raise ValueError("INDEX_INSTRUMENT_KEYS must contain at least one index mapping")
            normalized = {}
            for name, instrument in parsed.items():
                key, value = str(name).strip().upper(), str(instrument).strip()
                if not key or not value:
                    raise ValueError("Index names and instrument keys cannot be empty")
                normalized[key] = value
            object.__setattr__(self, "index_instrument_keys", normalized)
        else:
            object.__setattr__(self, "index_instrument_keys", {"NIFTY": self.instrument_key})


settings = Settings()
