import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _parse_hhmm(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    return int(parts[0]), int(parts[1])


def _parse_moves(raw: str | None) -> list[float]:
    if not raw:
        return [-100.0, -50.0, 50.0, 100.0]
    return [float(x.strip()) for x in raw.split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    instrument_key: str = os.getenv("INSTRUMENT_KEY", "NSE_INDEX|Nifty 50")
    # Adjustable strike_range (example payload uses 1000; extend or tighten anytime)
    strike_range: int = int(os.getenv("STRIKE_RANGE", "1000"))
    focus_window: int = int(os.getenv("FOCUS_WINDOW", "400"))
    interval_seconds: int = int(os.getenv("INTERVAL_SECONDS", "60"))
    agy_timeout_seconds: int = int(os.getenv("AGY_TIMEOUT_SECONDS", "35"))
    horizon_minutes: float = float(os.getenv("HORIZON_MINUTES", "30.0"))
    min_spot_move_for_agy: float = float(os.getenv("MIN_SPOT_MOVE_FOR_AGY", "6.0"))
    min_oi_change_pct_for_agy: float = float(os.getenv("MIN_OI_CHANGE_PCT_FOR_AGY", "2.0"))
    market_open: tuple[int, int] = _parse_hhmm(os.getenv("MARKET_OPEN_HHMM", "09:15"))
    market_close: tuple[int, int] = _parse_hhmm(os.getenv("MARKET_CLOSE_HHMM", "15:30"))
    enable_market_hours_gate: bool = os.getenv("ENABLE_MARKET_HOURS_GATE", "true").lower() == "true"
    isolation_service_dir: str = os.getenv(
        "ISOLATION_SERVICE_DIR",
        "/home/ubuntu/TheProjects/novag7/instrument_isolation_service_v1",
    )
    spot_moves: list[float] = None

    def __post_init__(self):
        if self.spot_moves is None:
            object.__setattr__(self, "spot_moves", _parse_moves(os.getenv("SPOT_MOVES")))


settings = Settings()
