"""Recover missed daily trading stages when the application starts intraday."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.config import (
    TIMEZONE, MARKET_OPEN_HOUR, MARKET_OPEN_MINUTE,
    MARKET_CLOSE_HOUR, MARKET_CLOSE_MINUTE, CANDLE_FETCH_SECOND,
)
from core.logger import get_logger
from repositories.isolation_repository import get_daily
from services.readiness_service import run_readiness_check
from services.isolation_service import run_ohlc_stage, run_isolation_stage
from services.storage_service import load_isolated_instruments
from services.candle_collection_service import backfill_today_candles
from services.websocket_feed_service import resume_feeds_from_daily_isolation

logger = get_logger(__name__)


def run_startup_recovery(now: datetime | None = None) -> dict:
    """Catch up readiness, NIFTY strike, option isolation, feeds and missed candles.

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
    market_close = current.replace(
        hour=MARKET_CLOSE_HOUR, minute=MARKET_CLOSE_MINUTE,
        second=CANDLE_FETCH_SECOND, microsecond=0,
    )

    if current < readiness_start:
        return {"status": "before_readiness_window", "trading_date": trading_date}

    # Recheck live dependencies on every intraday startup; a morning READY
    # record may be stale after a token rotation or network interruption.
    readiness_result = run_readiness_check()
    if not readiness_result.get("ready"):
        logger.error("Startup recovery stopped: infrastructure readiness is not ready")
        return {"status": "not_ready", "checks": readiness_result.get("checks", {})}

    completed = []
    if current >= ohlc_due:
        daily = get_daily(trading_date) or {}
        if not daily.get("ohlc") or not daily.get("strike_calculation"):
            result = run_ohlc_stage()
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

    if current >= market_open + timedelta(minutes=1) and current <= market_close:
        candle_result = backfill_today_candles(current)
        completed.append({"stage": "minute_candle_backfill", "result": candle_result})

    result = {
        "status": "recovered" if completed else "already_current",
        "trading_date": trading_date,
        "readiness": readiness_result,
        "completed_stages": completed,
    }
    logger.info("Startup workflow recovery finished: %s", result)
    return result
