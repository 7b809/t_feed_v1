"""Collect and backfill one-minute OHLC for NIFTY and isolated option instruments."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.config import (
    TIMEZONE, MARKET_OPEN_HOUR, MARKET_OPEN_MINUTE,
    MARKET_CLOSE_HOUR, MARKET_CLOSE_MINUTE, CANDLE_FETCH_SECOND,
)
from core.logger import get_logger
from services.fetch_ohlc import (
    NIFTY_INSTRUMENT_KEY, fetch_instruments_ohlc, fetch_intraday_candles,
)
from services.storage_service import (
    load_isolated_instruments, save_instrument_candle, save_historical_candle,
)

logger = get_logger(__name__)
INDEX_TRADING_SYMBOL = "NIFTY"


def _market_window(now: datetime) -> tuple[datetime, datetime]:
    local_now = now.astimezone(ZoneInfo(TIMEZONE))
    market_open = local_now.replace(
        hour=MARKET_OPEN_HOUR, minute=MARKET_OPEN_MINUTE, second=0, microsecond=0
    )
    market_close = local_now.replace(
        hour=MARKET_CLOSE_HOUR, minute=MARKET_CLOSE_MINUTE, second=0, microsecond=0
    ) + timedelta(seconds=CANDLE_FETCH_SECOND)
    return market_open, market_close


def _selected_instruments(isolation: dict) -> list[dict]:
    instruments = [{
        "trading_symbol": INDEX_TRADING_SYMBOL,
        "instrument_key": NIFTY_INSTRUMENT_KEY,
    }]
    selected = isolation.get("instruments") or {}
    for side in ("CE", "PE"):
        item = selected.get(side)
        if item and item.get("instrument_key") and item.get("trading_symbol"):
            instruments.append({
                "trading_symbol": item["trading_symbol"],
                "instrument_key": item["instrument_key"],
            })
    return instruments


def _parse_candle_timestamp(value) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError(f"Unsupported Upstox candle timestamp: {value!r}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(TIMEZONE))
    return parsed.astimezone(ZoneInfo(TIMEZONE))


def backfill_today_candles(now: datetime | None = None) -> dict:
    """Fill all completed one-minute candles for today's selected instruments.

    Upstox History V3 returns the current day's intraday candle series. Each
    stored candle is deduplicated by candle_end, so this can safely run after
    a restart without duplicating previously collected minutes. It also works
    after market close, using the configured close boundary as its cutoff.
    """
    current = (now or datetime.now(ZoneInfo(TIMEZONE))).astimezone(ZoneInfo(TIMEZONE))
    market_open, market_close = _market_window(current)
    if current < market_open + timedelta(minutes=1):
        return {"status": "outside_market_window", "trading_date": current.date().isoformat()}

    isolation = load_isolated_instruments()
    trading_date = current.date().isoformat()
    if not isolation or isolation.get("trading_date") != trading_date:
        return {"status": "awaiting_today_isolation", "trading_date": trading_date}

    instruments = _selected_instruments(isolation)
    completed_through = min(
        current.replace(second=0, microsecond=0),
        market_close.replace(second=0, microsecond=0),
    )
    saved_count = 0
    skipped_count = 0
    failed = []
    for instrument in instruments:
        symbol = instrument["trading_symbol"]
        key = instrument["instrument_key"]
        try:
            candles = fetch_intraday_candles(key)
            for raw in candles:
                if not isinstance(raw, (list, tuple)) or len(raw) < 6:
                    skipped_count += 1
                    continue
                candle_start = _parse_candle_timestamp(raw[0])
                candle_end = candle_start.replace(second=0, microsecond=0) + timedelta(minutes=1)
                if candle_start.date().isoformat() != trading_date:
                    continue
                if candle_start < market_open or candle_end > completed_through:
                    continue
                ohlc = {
                    "open": raw[1], "high": raw[2], "low": raw[3], "close": raw[4],
                }
                save_historical_candle(
                    trading_symbol=symbol,
                    instrument_key=key,
                    trading_date=trading_date,
                    candle_start=candle_start,
                    requested_at=current,
                    ohlc=ohlc,
                    volume=raw[5],
                    open_interest=raw[6] if len(raw) > 6 else None,
                )
                saved_count += 1
        except Exception as exc:
            logger.exception("Intraday candle backfill failed for %s", symbol)
            failed.append({"trading_symbol": symbol, "instrument_key": key, "error": str(exc)})

    result = {
        "status": "completed" if not failed else "partial",
        "trading_date": trading_date,
        "completed_through": completed_through.isoformat(),
        "instrument_count": len(instruments),
        "saved_count": saved_count,
        "skipped_count": skipped_count,
        "failed": failed,
    }
    logger.info("Intraday candle backfill %s | saved=%s | failed=%s",
                result["status"], saved_count, len(failed))
    return result


def run_candles_stage(now: datetime | None = None) -> dict:
    """Fetch the latest completed minute at HH:MM:10 after isolation exists."""
    current = now or datetime.now(ZoneInfo(TIMEZONE))
    current = current.astimezone(ZoneInfo(TIMEZONE))
    market_open, market_close = _market_window(current)
    first_completed_minute_tick = market_open + timedelta(minutes=1, seconds=CANDLE_FETCH_SECOND)
    if current < first_completed_minute_tick or current > market_close:
        return {"status": "outside_market_window", "requested_at": current.isoformat()}

    isolation = load_isolated_instruments()
    trading_date = current.date().isoformat()
    if not isolation or isolation.get("trading_date") != trading_date:
        return {"status": "awaiting_today_isolation", "trading_date": trading_date}

    instruments = _selected_instruments(isolation)
    if len(instruments) < 2:
        return {"status": "no_selected_option_instruments", "trading_date": trading_date}

    candle_end = current.replace(second=0, microsecond=0)
    candle_start = candle_end - timedelta(minutes=1)
    quotes = fetch_instruments_ohlc([item["instrument_key"] for item in instruments])

    saved, failed = [], []
    for item in instruments:
        key = item["instrument_key"]
        quote = quotes.get(key)
        if not quote:
            failed.append({"trading_symbol": item["trading_symbol"], "instrument_key": key, "error": "quote_missing"})
            continue
        try:
            path = save_instrument_candle(
                trading_symbol=item["trading_symbol"],
                instrument_key=key,
                trading_date=trading_date,
                candle_start=candle_start,
                candle_end=candle_end,
                requested_at=current,
                quote=quote,
            )
            saved.append({"trading_symbol": item["trading_symbol"], "path": path})
        except Exception as exc:
            logger.exception("Could not save candle for %s", item["trading_symbol"])
            failed.append({"trading_symbol": item["trading_symbol"], "instrument_key": key, "error": str(exc)})

    result = {
        "status": "completed" if not failed else "partial",
        "trading_date": trading_date,
        "candle_start": candle_start.isoformat(),
        "candle_end": candle_end.isoformat(),
        "requested_at": current.isoformat(),
        "requested_count": len(instruments),
        "saved_count": len(saved),
        "failed": failed,
        "files": saved,
    }
    logger.info(
        "Minute OHLC collection %s | candle_end=%s | saved=%s/%s | failed=%s",
        result["status"], candle_end.isoformat(), len(saved), len(instruments), len(failed),
    )
    return result
