"""Recover missed daily trading stages when the application starts intraday."""
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.config import (
    TIMEZONE, MARKET_OPEN_HOUR, MARKET_OPEN_MINUTE,
    CANDLE_FETCH_SECOND,
)
from core.logger import get_logger
from repositories.isolation_repository import get_daily
from services.readiness_service import run_readiness_check
from services.isolation_service import run_ohlc_stage, run_isolation_stage
from services.fetch_ohlc import NIFTY_INSTRUMENT_KEY, fetch_intraday_candles
from services.storage_service import load_isolated_instruments
from services.candle_collection_service import backfill_today_candles
from services.websocket_feed_service import resume_feeds_from_daily_isolation

logger = get_logger(__name__)


def _parse_timestamp(value) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(TIMEZONE))
    return parsed.astimezone(ZoneInfo(TIMEZONE))


def _historical_opening_quote(trading_date: str, market_open: datetime) -> dict:
    """Recreate the missed 09:16 strike input from the completed 09:15 one-minute candle."""
    candles = fetch_intraday_candles(NIFTY_INSTRUMENT_KEY)
    for raw in candles:
        if not isinstance(raw, (list, tuple)) or len(raw) < 5:
            continue
        candle_start = _parse_timestamp(raw[0])
        if candle_start.date().isoformat() != trading_date or candle_start != market_open:
            continue
        try:
            close = float(raw[4])
        except (TypeError, ValueError, OverflowError) as exc:
            raise RuntimeError("Historical NIFTY opening candle has an invalid close") from exc
        if not math.isfinite(close) or close <= 0:
            raise RuntimeError("Historical NIFTY opening candle has an invalid close")
        ohlc = {"open": raw[1], "high": raw[2], "low": raw[3], "close": raw[4]}
        return {
            "instrument_key": NIFTY_INSTRUMENT_KEY,
            "last_price": close,
            "ohlc": ohlc,
            "previous_ohlc": None,
            "price_source": "upstox_history_v3_09:15_1m_close",
        }
    raise RuntimeError(
        f"Upstox History V3 did not return the {trading_date} 09:15 NIFTY one-minute candle; "
        "refusing to calculate the missed 09:16 strike from a later live price"
    )


def run_startup_recovery(now: datetime | None = None) -> dict:
    """Catch up readiness, 09:16 strike, option isolation, feeds and missed candles.

    Readiness is revalidated on every intraday process start. Persisted successful
    market stages are reused, while candle files deduplicate by candle_end.
    """
    current = (now or datetime.now(ZoneInfo(TIMEZONE))).astimezone(ZoneInfo(TIMEZONE))
    trading_date = current.date().isoformat()
    if current.weekday() >= 5:
        return {"status": "non_trading_weekday", "trading_date": trading_date}

    readiness_start = current.replace(hour=9, minute=0, second=0, microsecond=0)
    ohlc_due = current.replace(hour=9, minute=16, second=CANDLE_FETCH_SECOND, microsecond=0)
    isolation_due = current.replace(hour=9, minute=18, second=CANDLE_FETCH_SECOND, microsecond=0)
    market_open = current.replace(hour=MARKET_OPEN_HOUR, minute=MARKET_OPEN_MINUTE, second=0, microsecond=0)

    if current < readiness_start:
        return {"status": "before_readiness_window", "trading_date": trading_date}

    readiness_result = run_readiness_check()
    if not readiness_result.get("ready"):
        logger.error("Startup recovery stopped: infrastructure readiness is not ready")
        return {"status": "not_ready", "checks": readiness_result.get("checks", {})}

    completed = []
    if current >= ohlc_due:
        daily = get_daily(trading_date) or {}
        if not daily.get("ohlc") or not daily.get("strike_calculation"):
            opening_quote = _historical_opening_quote(trading_date, market_open)
            result = run_ohlc_stage(quote_override=opening_quote)
            completed.append({"stage": "nifty_ohlc", "result": result})

    if current >= isolation_due:
        daily = get_daily(trading_date) or {}
        isolation_file = load_isolated_instruments()
        file_is_current = bool(isolation_file and isolation_file.get("trading_date") == trading_date)
        if not daily.get("isolation") or not file_is_current:
            result = run_isolation_stage()
            completed.append({"stage": "nifty_isolation_and_feeds", "result": result})
        else:
            workers = resume_feeds_from_daily_isolation()
            completed.append({"stage": "websocket_resume", "workers": workers})

    if current >= market_open + timedelta(minutes=1):
        # Use actual time after recovery API calls, so candles completed while
        # recovery was running are included too. The backfill caps at market close.
        candle_result = backfill_today_candles()
        completed.append({"stage": "minute_candle_backfill", "result": candle_result})

    result = {
        "status": "recovered" if completed else "already_current",
        "trading_date": trading_date,
        "readiness": readiness_result,
        "completed_stages": completed,
    }
    logger.info("Startup workflow recovery finished: %s", result)
    return result
