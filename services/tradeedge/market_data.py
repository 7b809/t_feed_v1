"""Standalone Upstox V3 candle loader for XM-TradeEdgePro.

TradeEdge deliberately owns its market-data retrieval path. It does not depend
on the shared live-SR candle builder or its local candle backup files.
Historical requests are split into inclusive windows of at most seven
calendar days, then merged with today's intraday response.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core.logger import get_logger
from services.tradeedge.strategy import parse_time

logger = get_logger(__file__)
_MARKET_TZ = ZoneInfo("Asia/Kolkata")
_MAX_BATCH_DAYS = 7


def _as_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    converter = getattr(value, "to_dict", None)
    if callable(converter):
        try:
            converted = converter()
            if isinstance(converted, dict):
                return converted
        except Exception:
            logger.debug("[tradeedge-data] response to_dict conversion failed", exc_info=True)
    data = getattr(value, "data", None)
    if data is not None:
        if isinstance(data, dict):
            return {"data": data}
        nested = _as_mapping(data)
        if nested:
            return {"data": nested}
    return {}


def _extract_candles(response: Any) -> list[Any]:
    if isinstance(response, list):
        return response
    payload = _as_mapping(response)
    status = str(payload.get("status") or "").lower()
    if status and status not in {"success", "ok"}:
        raise RuntimeError(f"Upstox candle API returned status={status}")

    data = payload.get("data")
    if isinstance(data, list):
        return data
    if not isinstance(data, dict) and data is not None:
        data = _as_mapping(data)
    if isinstance(data, dict):
        candles = data.get("candles")
        if isinstance(candles, list):
            return candles

    candles = payload.get("candles")
    return candles if isinstance(candles, list) else []


def _normalize_candle(raw: Any) -> dict[str, Any] | None:
    try:
        if isinstance(raw, (list, tuple)) and len(raw) >= 5:
            stamp, open_, high, low, close = raw[:5]
            volume = raw[5] if len(raw) > 5 else 0
        elif isinstance(raw, dict):
            stamp = raw.get("timestamp") or raw.get("time") or raw.get("ts")
            open_ = raw.get("open", raw.get("o"))
            high = raw.get("high", raw.get("h"))
            low = raw.get("low", raw.get("l"))
            close = raw.get("close", raw.get("c"))
            volume = raw.get("volume", raw.get("vol", 0))
        else:
            return None

        dt = parse_time(stamp)
        if dt is None:
            return None
        dt = dt.replace(second=0, microsecond=0).astimezone(_MARKET_TZ)
        values = [float(open_), float(high), float(low), float(close)]
        if not all(math.isfinite(value) for value in values):
            return None
        try:
            volume_value = float(volume or 0)
            if not math.isfinite(volume_value):
                volume_value = 0.0
        except (TypeError, ValueError):
            volume_value = 0.0
        return {
            "timestamp": dt.isoformat(),
            "open": values[0],
            "high": values[1],
            "low": values[2],
            "close": values[3],
            "volume": volume_value,
        }
    except (TypeError, ValueError, OverflowError):
        return None


def _build_api(sdk_module: Any = None, token_getter=None):
    if sdk_module is None:
        try:
            import upstox_client as sdk_module  # type: ignore
        except ImportError as exc:
            raise RuntimeError("upstox-python-sdk is not installed") from exc

    if token_getter is None:
        from services.token_service import token_service
        token_getter = token_service.get_access_token

    token = token_getter()
    if not token:
        raise RuntimeError("No Upstox access token available for TradeEdge history")
    sdk_config = sdk_module.Configuration()
    sdk_config.access_token = token
    client = sdk_module.ApiClient(sdk_config)
    return sdk_module.HistoryV3Api(client)


def _date_batches(start: date, end: date):
    """Yield inclusive date ranges containing no more than seven dates."""
    cursor = start
    while cursor <= end:
        batch_end = min(cursor + timedelta(days=_MAX_BATCH_DAYS - 1), end)
        yield cursor, batch_end
        cursor = batch_end + timedelta(days=1)



def fetch_tradeedge_intraday_candles(
    instrument_key: str,
    *,
    sdk_module: Any = None,
    token_getter=None,
) -> list[dict[str, Any]]:
    """Fetch only today's Upstox V3 1-minute candles for live polling."""
    key = str(instrument_key or "").strip()
    if not key:
        raise ValueError("TradeEdge instrument_key is required")

    api = _build_api(sdk_module=sdk_module, token_getter=token_getter)
    try:
        response = api.get_intra_day_candle_data(key, "minutes", "1")
        raw_candles = _extract_candles(response)
    except Exception as exc:
        raise RuntimeError(
            f"Intraday candle fetch failed for {key}: {type(exc).__name__}: {exc}"
        ) from exc

    merged: dict[str, dict[str, Any]] = {}
    for raw in raw_candles:
        candle = _normalize_candle(raw)
        if candle is not None:
            merged[candle["timestamp"]] = candle

    result = sorted(merged.values(), key=lambda item: item["timestamp"])
    logger.info(
        "[tradeedge-data] intraday poll complete instrument=%s raw=%d accepted=%d",
        key, len(raw_candles), len(result),
    )
    return result

def fetch_tradeedge_candles(
    instrument_key: str,
    lookback_days: int = 30,
    *,
    now: datetime | None = None,
    sdk_module: Any = None,
    token_getter=None,
) -> list[dict[str, Any]]:
    """Fetch historical batches plus today's intraday candles for one instrument.

    The lookback is measured in calendar dates, not trading days. Weekends and
    exchange holidays remain inside the requested date windows; the exchange
    simply returns no candles for those dates.
    """
    key = str(instrument_key or "").strip()
    if not key:
        raise ValueError("TradeEdge instrument_key is required")

    current = now or datetime.now(_MARKET_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_MARKET_TZ)
    else:
        current = current.astimezone(_MARKET_TZ)

    days = max(1, min(30, int(lookback_days)))
    today = current.date()
    historical_start = today - timedelta(days=days - 1)
    historical_end = today - timedelta(days=1)

    api = _build_api(sdk_module=sdk_module, token_getter=token_getter)
    merged: dict[str, dict[str, Any]] = {}
    batch_count = 0

    if historical_start <= historical_end:
        for from_date, to_date in _date_batches(historical_start, historical_end):
            batch_count += 1
            logger.info(
                "[tradeedge-data] historical request instrument=%s from=%s to=%s batch=%d",
                key, from_date.isoformat(), to_date.isoformat(), batch_count,
            )
            try:
                response = api.get_historical_candle_data1(
                    key, "minutes", "1", to_date.isoformat(), from_date.isoformat()
                )
                raw_candles = _extract_candles(response)
            except Exception as exc:
                raise RuntimeError(
                    f"Historical candle batch failed for {key} "
                    f"from={from_date.isoformat()} to={to_date.isoformat()}: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc

            accepted = 0
            for raw in raw_candles:
                candle = _normalize_candle(raw)
                if candle is None:
                    continue
                merged[candle["timestamp"]] = candle
                accepted += 1
            logger.info(
                "[tradeedge-data] historical batch complete instrument=%s "
                "from=%s to=%s raw=%d accepted=%d",
                key, from_date.isoformat(), to_date.isoformat(),
                len(raw_candles), accepted,
            )

    try:
        intraday_response = api.get_intra_day_candle_data(key, "minutes", "1")
        intraday_raw = _extract_candles(intraday_response)
    except Exception as exc:
        raise RuntimeError(
            f"Intraday candle fetch failed for {key}: {type(exc).__name__}: {exc}"
        ) from exc

    intraday_accepted = 0
    for raw in intraday_raw:
        candle = _normalize_candle(raw)
        if candle is None:
            continue
        # Today's intraday response wins if an API range overlaps by minute.
        merged[candle["timestamp"]] = candle
        intraday_accepted += 1

    result = sorted(merged.values(), key=lambda item: item["timestamp"])
    logger.info(
        "[tradeedge-data] fetch complete instrument=%s historical_batches=%d "
        "intraday_raw=%d intraday_accepted=%d merged_candles=%d",
        key, batch_count, len(intraday_raw), intraday_accepted, len(result),
    )
    return result
