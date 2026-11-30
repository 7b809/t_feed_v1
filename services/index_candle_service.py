"""Fetch and merge historical plus current-session one-minute option candles."""
from __future__ import annotations
import math
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo
import upstox_client
from upstox_client.rest import ApiException
from core.config import TIMEZONE
from core.logger import get_logger
from core.upstox_errors import parse_api_exception
from services.index_service_errors import IndexSignalServiceError
from services.upstox_client_factory import get_upstox_api_client

logger = get_logger(__file__)
_INTERVAL = timedelta(minutes=1)

def get_history_api() -> upstox_client.HistoryV3Api:
    """Create the official Upstox History V3 API client."""
    return upstox_client.HistoryV3Api(get_upstox_api_client())

def _as_dict(response: Any) -> dict[str, Any]:
    if isinstance(response, dict):
        return response
    if hasattr(response, "to_dict"):
        payload = response.to_dict()
        return payload if isinstance(payload, dict) else {}
    return {}

def _extract_candles(response: Any) -> list[Any]:
    payload = _as_dict(response)
    data = payload.get("data")
    candles = data.get("candles") if isinstance(data, dict) else data if isinstance(data, list) else payload.get("candles")
    return candles if isinstance(candles, list) else []

def _parse_timestamp(value: Any, tz: ZoneInfo) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        epoch = float(value)
        if abs(epoch) > 10_000_000_000:
            epoch /= 1000.0
        try:
            return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(tz)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed.astimezone(tz)

def _parse_candle(row: Any, tz: ZoneInfo) -> dict[str, Any] | None:
    if isinstance(row, dict):
        timestamp_raw = row.get("timestamp") or row.get("time")
        values_raw = (row.get("open"), row.get("high"), row.get("low"), row.get("close"))
        volume_raw = row.get("volume")
        oi_raw = row.get("open_interest", row.get("oi"))
    elif isinstance(row, (list, tuple)) and len(row) >= 5:
        timestamp_raw, *values_raw = row[:5]
        volume_raw = row[5] if len(row) > 5 else None
        oi_raw = row[6] if len(row) > 6 else None
    else:
        return None
    timestamp = _parse_timestamp(timestamp_raw, tz)
    if timestamp is None:
        return None
    try:
        open_price, high, low, close = (float(value) for value in values_raw)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (open_price, high, low, close)) or high < low:
        return None
    def optional_number(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None
    return {
        "timestamp": timestamp.isoformat(timespec="seconds"),
        "open": open_price, "high": high, "low": low, "close": close,
        "volume": optional_number(volume_raw),
        "open_interest": optional_number(oi_raw),
    }

def _local_now(now: datetime | None = None) -> datetime:
    tz = ZoneInfo(TIMEZONE)
    value = now or datetime.now(tz)
    return value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz)

def filter_confirmed_one_minute_candles(candles: list[dict[str, Any]], *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Drop the current unfinished minute and any future-dated candle."""
    local_now = _local_now(now)
    tz = ZoneInfo(TIMEZONE)
    return [
        candle for candle in candles
        if (timestamp := _parse_timestamp(candle.get("timestamp"), tz)) is not None
        and timestamp + _INTERVAL <= local_now
    ]

def fetch_merged_one_minute_candles(
    instrument_key: str,
    *,
    lookback_days: int = 11,
    now: datetime | None = None,
    history_api: Any = None,
) -> dict[str, Any]:
    """Fetch 11 calendar days of history in <=7-day batches, then today's intraday candles.

    Historical windows exclude today. Intraday rows override historical rows
    when duplicate candle timestamps occur.
    """
    if not isinstance(lookback_days, int) or isinstance(lookback_days, bool) or lookback_days < 1:
        raise ValueError("lookback_days must be a positive integer.")
    if not isinstance(instrument_key, str) or not instrument_key.strip():
        raise ValueError("instrument_key is required.")
    local_now = _local_now(now)
    today = local_now.date()
    history_start = today - timedelta(days=lookback_days)
    history_end = today - timedelta(days=1)
    api = history_api or get_history_api()
    historical_raw: list[Any] = []
    batch_details: list[dict[str, Any]] = []
    cursor = history_start
    try:
        while cursor <= history_end:
            batch_end = min(cursor + timedelta(days=6), history_end)
            response = api.get_historical_candle_data1(
                instrument_key, "minutes", "1", batch_end.isoformat(), cursor.isoformat()
            )
            rows = _extract_candles(response)
            historical_raw.extend(rows)
            batch_details.append({"from_date": cursor.isoformat(), "to_date": batch_end.isoformat(), "rows": len(rows)})
            cursor = batch_end + timedelta(days=1)
        intraday_response = api.get_intra_day_candle_data(instrument_key, "minutes", "1")
        intraday_raw = _extract_candles(intraday_response)
    except ApiException as exc:
        error = parse_api_exception(exc)
        logger.warning("Upstox candle fetch failed | instrument=%s | code=%s | http=%s", instrument_key, error.get("error_code"), error.get("http_status"))
        raise IndexSignalServiceError(error.get("message") or "Upstox rejected the candle request.", status_code=error.get("http_status") or 502, step="CANDLE_FETCH", details={"instrument_key": instrument_key, "upstream_error": error}) from None
    except Exception as exc:
        logger.exception("Unexpected candle fetch failure | instrument=%s", instrument_key)
        raise IndexSignalServiceError("Could not retrieve historical and intraday candles.", status_code=503, step="CANDLE_FETCH", details={"instrument_key": instrument_key, "reason": type(exc).__name__}) from None

    tz = ZoneInfo(TIMEZONE)
    merged: dict[datetime, dict[str, Any]] = {}
    historical_count = intraday_count = 0
    for row in historical_raw:
        candle = _parse_candle(row, tz)
        if candle is not None:
            timestamp = _parse_timestamp(candle["timestamp"], tz)
            if timestamp is not None:
                merged[timestamp] = candle
                historical_count += 1
    for row in intraday_raw:
        candle = _parse_candle(row, tz)
        if candle is not None:
            timestamp = _parse_timestamp(candle["timestamp"], tz)
            if timestamp is not None:
                merged[timestamp] = candle
                intraday_count += 1
    ordered = [merged[key] for key in sorted(merged)]
    confirmed = filter_confirmed_one_minute_candles(ordered, now=local_now)
    return {
        "instrument_key": instrument_key,
        "interval": "1minute",
        "lookback_days": lookback_days,
        "historical_batches": batch_details,
        "historical_candle_count": historical_count,
        "intraday_candle_count": intraday_count,
        "merged_candle_count": len(ordered),
        "confirmed_candles": confirmed,
    }
