"""Return index option instruments with provider-sourced market quotes and Greeks."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

API_BASE = "https://api.upstox.com"
IST = ZoneInfo("Asia/Kolkata")
TIMEOUT = (5, 25)
QUOTE_BATCH_SIZE = 500
GREEKS_BATCH_SIZE = 50
CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "index_mapping.json"


def load_index_config() -> dict[str, dict[str, Any]]:
    payload = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not payload:
        raise ValueError("Index mapping configuration must be a non-empty JSON object.")
    return payload


def parse_expiry(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def select_nearest_expiry(contracts: list[dict[str, Any]], today: date | None = None) -> str:
    today = today or datetime.now(IST).date()
    expiries = {
        expiry.isoformat()
        for item in contracts
        if (expiry := parse_expiry(item.get("expiry"))) is not None and expiry >= today
    }
    if not expiries:
        raise ValueError("Upstox returned no contracts with a valid future expiry.")
    return min(expiries)


def _request_json(path: str, token: str, params: dict[str, str]) -> dict[str, Any]:
    response = requests.get(
        f"{API_BASE}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Api-Version": "2.0",
        },
        params=params,
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"Unexpected Upstox response type for {path}.")
    if payload.get("status") == "error":
        errors = payload.get("errors") or []
        message = "; ".join(
            str(item.get("message") or item) if isinstance(item, dict) else str(item)
            for item in errors
        )
        raise RuntimeError(message or f"Upstox API returned an error for {path}.")
    return payload


def _response_data(payload: dict[str, Any], endpoint: str) -> dict[str, Any]:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError(f"Upstox {endpoint} response did not contain quote data.")
    return data


def _find_quote(data: dict[str, Any], instrument_key: str) -> Any | None:
    for item in data.values():
        token = _field(item, "instrument_token") or _field(item, "instrument_key")
        if token == instrument_key:
            return item
    # Upstox response object keys commonly replace the instrument-key pipe with a colon.
    normalized = instrument_key.replace("|", ":")
    item = data.get(normalized)
    if item is not None:
        return item
    return data.get(instrument_key)


def _field(value: Any, name: str):
    """Read a field from either an SDK model object or a dictionary response."""
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)


def select_latest_intraday_candle(candles: list[Any]) -> tuple[str, float]:
    """Select the newest valid candle by timestamp and return its close price."""
    valid: list[tuple[datetime, str, float]] = []
    for candle in candles or []:
        if not isinstance(candle, (list, tuple)) or len(candle) < 5:
            continue
        try:
            timestamp_text = str(candle[0])
            timestamp = datetime.fromisoformat(timestamp_text)
            close = float(candle[4])
        except (TypeError, ValueError):
            continue
        if close > 0 and close == close and abs(close) != float("inf"):
            valid.append((timestamp, timestamp_text, close))

    if not valid:
        raise ValueError("Upstox intraday API returned no valid candles for the underlying index.")

    _, timestamp_text, close = max(valid, key=lambda item: item[0])
    return timestamp_text, close


def _parse_ohlc_timestamp(value: Any) -> datetime | None:
    """Parse Upstox OHLC timestamps (epoch milliseconds or ISO-8601) into IST."""
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)) or str(value).strip().isdigit():
            return datetime.fromtimestamp(float(value) / 1000, tz=IST)
        parsed = datetime.fromisoformat(str(value))
        return parsed.replace(tzinfo=IST) if parsed.tzinfo is None else parsed.astimezone(IST)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def select_latest_market_quote_ohlc(data: dict[str, Any], instrument_key: str) -> tuple[str, float]:
    """Select the newest valid one-minute live/previous OHLC candle for the index."""
    quote = _find_quote(data, instrument_key)
    if quote is None:
        raise ValueError(f"Upstox OHLC quote response did not contain '{instrument_key}'.")
    valid: list[tuple[datetime, float]] = []
    for field_name in ("live_ohlc", "prev_ohlc"):
        candle = _field(quote, field_name)
        if candle is None:
            continue
        timestamp = _parse_ohlc_timestamp(_field(candle, "ts"))
        close = _number(_field(candle, "close"))
        if timestamp is not None and close is not None and close > 0:
            valid.append((timestamp, float(close)))
    if not valid:
        raise ValueError(
            f"Upstox I1 OHLC response contained no valid live_ohlc or prev_ohlc candle for '{instrument_key}'."
        )
    timestamp, close = max(valid, key=lambda item: item[0])
    return timestamp.isoformat(), close


def fetch_latest_ohlc_candle(instrument_key: str, token: str) -> tuple[str, float]:
    """Fallback: fetch the latest one-minute candle from Market Quote V3 (I1)."""
    try:
        import upstox_client
    except ImportError as exc:
        raise RuntimeError(
            "The upstox-python SDK is required for Market Quote V3 OHLC fallback."
        ) from exc

    configuration = upstox_client.Configuration()
    configuration.access_token = token
    api_client = upstox_client.ApiClient(configuration)
    api = upstox_client.MarketQuoteV3Api(api_client)
    try:
        response = api.get_market_quote_ohlc("I1", instrument_key=instrument_key)
    except Exception as exc:
        raise RuntimeError(
            f"Upstox Market Quote V3 I1 OHLC fallback failed for '{instrument_key}': {str(exc)[:300]}"
        ) from exc
    data = _field(response, "data")
    if not isinstance(data, dict):
        raise ValueError("Upstox Market Quote V3 I1 response did not contain quote data.")
    return select_latest_market_quote_ohlc(data, instrument_key)


def fetch_latest_intraday_candle(instrument_key: str, token: str) -> tuple[str, float, str]:
    """Prefer Market Quote V3 one-minute OHLC; fall back to History V3 intraday candles."""
    try:
        timestamp, close = fetch_latest_ohlc_candle(instrument_key, token)
        return timestamp, close, "upstox_v3_market_quote_ohlc_I1"
    except Exception as ohlc_error:
        ohlc_message = str(ohlc_error)[:250]

    try:
        import upstox_client
    except ImportError as exc:
        raise RuntimeError(
            "Market Quote V3 I1 OHLC failed and the upstox-python SDK is unavailable for History V3 fallback. "
            f"OHLC error: {ohlc_message}"
        ) from exc

    configuration = upstox_client.Configuration()
    configuration.access_token = token
    api_client = upstox_client.ApiClient(configuration)
    history_api = upstox_client.HistoryV3Api(api_client)
    try:
        response = history_api.get_intra_day_candle_data(instrument_key, "minutes", "1")
        data = _field(response, "data")
        candles = _field(data, "candles")
        if not candles:
            raise ValueError("History V3 returned no one-minute candles.")
        timestamp, close = select_latest_intraday_candle(candles)
        return timestamp, close, "upstox_v3_intraday_1m_close"
    except Exception as history_error:
        raise RuntimeError(
            f"No usable one-minute candle for '{instrument_key}'. "
            f"Market Quote V3 I1 primary failed: {ohlc_message}. "
            f"History V3 intraday fallback failed: {str(history_error)[:250]}"
        ) from history_error


def fetch_option_contracts(
    instrument_key: str, token: str, expiry_selector: str | None
) -> list[dict[str, Any]]:
    params = {"instrument_key": instrument_key}
    if expiry_selector and expiry_selector.casefold() != "nearest":
        params["expiry_date"] = expiry_selector
    payload = _request_json("/v2/option/contract", token, params)
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("Upstox option-contract response did not contain a contract array.")
    return [item for item in data if isinstance(item, dict)]


def resolve_expiry(
    contracts: list[dict[str, Any]], selector: str | None, today: date | None = None
) -> str:
    today = today or datetime.now(IST).date()
    if selector and selector.casefold() != "nearest":
        requested_date = parse_expiry(selector)
        if requested_date is not None:
            matching = [
                parse_expiry(item.get("expiry"))
                for item in contracts
                if parse_expiry(item.get("expiry")) == requested_date
            ]
            if not matching or requested_date < today:
                raise ValueError(f"No valid contracts returned for expiry {selector}.")
            return requested_date.isoformat()
    return select_nearest_expiry(contracts, today=today)


def filter_contracts(
    contracts: list[dict[str, Any]],
    underlying_key: str,
    expiry: str,
    lower_strike: float,
    upper_strike: float,
) -> list[dict[str, Any]]:
    selected: dict[str, dict[str, Any]] = {}
    for item in contracts:
        if item.get("underlying_key") != underlying_key:
            continue
        if parse_expiry(item.get("expiry")) != date.fromisoformat(expiry):
            continue
        option_type = str(item.get("instrument_type", "")).upper()
        if option_type not in {"CE", "PE"}:
            continue
        instrument_key = item.get("instrument_key")
        trading_symbol = item.get("trading_symbol")
        try:
            strike = float(item.get("strike_price"))
        except (TypeError, ValueError):
            continue
        if not instrument_key or not trading_symbol:
            continue
        if not lower_strike <= strike <= upper_strike:
            continue
        key = str(instrument_key)
        selected[key] = {
            "instrument_key": key,
            "trading_symbol": str(trading_symbol),
            "instrument_type": option_type,
            "strike_price": strike,
            "expiry": expiry,
            "_type_order": 0 if option_type == "CE" else 1,
        }
    return sorted(
        selected.values(),
        key=lambda row: (row["strike_price"], row["_type_order"], row["instrument_key"]),
    )


def _chunks(values: list[str], size: int):
    for offset in range(0, len(values), size):
        yield values[offset:offset + size]


def fetch_full_quotes(
    instrument_keys: list[str], token: str
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Fetch V3 full quotes in provider-supported batches of at most 500."""
    quotes: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for batch_number, batch in enumerate(_chunks(instrument_keys, QUOTE_BATCH_SIZE), start=1):
        try:
            payload = _request_json(
                "/v3/market-quote/quotes", token, {"instrument_key": ",".join(batch)}
            )
            data = _response_data(payload, "full-market-quote")
            for key in batch:
                quote = _find_quote(data, key)
                if quote is not None:
                    quotes[key] = quote
        except (requests.exceptions.RequestException, RuntimeError, ValueError) as exc:
            errors.append(f"quotes batch {batch_number}: {str(exc)[:300]}")
    return quotes, errors


def fetch_option_greeks(
    instrument_keys: list[str], token: str
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Fetch V3 option Greeks in provider-supported batches of at most 50."""
    greeks: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for batch_number, batch in enumerate(_chunks(instrument_keys, GREEKS_BATCH_SIZE), start=1):
        try:
            payload = _request_json(
                "/v3/market-quote/option-greek", token, {"instrument_key": ",".join(batch)}
            )
            data = _response_data(payload, "option-greek")
            for key in batch:
                item = _find_quote(data, key)
                if item is not None:
                    greeks[key] = item
        except (requests.exceptions.RequestException, RuntimeError, ValueError) as exc:
            errors.append(f"Greeks batch {batch_number}: {str(exc)[:300]}")
    return greeks, errors


def _number(value: Any) -> float | int | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not (result == result and abs(result) != float("inf")):
        return None
    return int(result) if result.is_integer() else result


def _quote_value(quote: dict[str, Any] | None, greek: dict[str, Any] | None, *keys: str):
    for source in (quote, greek):
        if not isinstance(source, dict):
            continue
        for key in keys:
            value = _number(source.get(key))
            if value is not None:
                return value
    return None


def _greek_fields(data: dict[str, Any] | None) -> dict[str, float | int | None]:
    data = data or {}
    return {
        "delta": _number(data.get("delta")),
        "gamma": _number(data.get("gamma")),
        "theta": _number(data.get("theta")),
        "vega": _number(data.get("vega")),
        "iv": _number(data.get("iv")),
    }


def build_response(
    index_name: str,
    config: dict[str, Any],
    spot_ltp: float,
    expiry: str,
    range_points: float,
    options: list[dict[str, Any]],
    quotes: dict[str, dict[str, Any]],
    greeks: dict[str, dict[str, Any]],
    quote_errors: list[str] | None = None,
    greek_errors: list[str] | None = None,
    generated_at: datetime | None = None,
    spot_candle_timestamp: str | None = None,
    spot_source: str = "upstox_v3_intraday_1m_close",
) -> dict[str, Any]:
    generated_at = generated_at or datetime.now(IST)
    underlying_key = config["instrument_key"]
    lower = spot_ltp - range_points
    upper = spot_ltp + range_points
    all_keys = [item["instrument_key"] for item in options] + [underlying_key]
    quote_errors = quote_errors or []
    greek_errors = greek_errors or []

    instruments: list[dict[str, Any]] = []
    missing_quotes: list[str] = []
    missing_greeks: list[str] = []

    for item in options:
        key = item["instrument_key"]
        quote = quotes.get(key)
        greek = greeks.get(key)
        if quote is None:
            missing_quotes.append(key)
        if greek is None:
            missing_greeks.append(key)
        previous_close = _quote_value(quote, greek, "prev_close_price", "cp")
        instruments.append({
            "instrument_key": key,
            "trading_symbol": item["trading_symbol"],
            "instrument_type": item["instrument_type"],
            "strike_price": item["strike_price"],
            "expiry": item["expiry"],
            "ltp": _quote_value(quote, greek, "last_price"),
            "oi": _quote_value(quote, greek, "oi"),
            "volume": _quote_value(quote, greek, "volume"),
            "previous_close": previous_close,
            "greeks": _greek_fields(greek),
        })

    index_quote = quotes.get(underlying_key)
    if index_quote is None:
        missing_quotes.append(underlying_key)
    index_ltp = _quote_value(index_quote, None, "last_price")
    if index_ltp is None:
        index_ltp = _number(spot_ltp)
    index_previous_close = _quote_value(index_quote, None, "prev_close_price", "cp")
    ohlc = index_quote.get("ohlc") if isinstance(index_quote, dict) else None
    ohlc = ohlc if isinstance(ohlc, dict) else {}
    percent_change = None
    if index_ltp is not None and index_previous_close not in (None, 0):
        percent_change = round((float(index_ltp) - float(index_previous_close)) / float(index_previous_close) * 100, 4)

    instruments.append({
        "instrument_key": underlying_key,
        "trading_symbol": config["trading_symbol"],
        "instrument_type": "INDEX",
        "strike_price": None,
        "expiry": None,
        "ltp": index_ltp,
        "oi": None,
        "volume": _quote_value(index_quote, None, "volume"),
        "previous_close": index_previous_close,
        "greeks": None,
        "ohlc": {
            "open": _number(ohlc.get("open")),
            "high": _number(ohlc.get("high")),
            "low": _number(ohlc.get("low")),
            "close": _number(ohlc.get("close")),
        },
        "percent_change": percent_change,
    })

    if not spot_candle_timestamp:
        raise ValueError("The underlying index's latest candle timestamp is required for metadata.end_time.")
    try:
        candle_datetime = datetime.fromisoformat(spot_candle_timestamp)
    except ValueError as exc:
        raise ValueError("The underlying index candle timestamp is not a valid ISO-8601 datetime.") from exc
    if candle_datetime.tzinfo is None:
        candle_datetime = candle_datetime.replace(tzinfo=IST)
    trade_date = candle_datetime.astimezone(IST).date()
    session_start = datetime.combine(trade_date, time(9, 15), tzinfo=IST)
    failed_batches = len(quote_errors) + len(greek_errors)
    missing_data = bool(missing_quotes or missing_greeks)
    status = "partial" if failed_batches or missing_data else "complete"

    return {
        "metadata": {
            "index": index_name,
            "underlying_instrument_key": underlying_key,
            "underlying_trading_symbol": config["trading_symbol"],
            "spot_ltp": _number(spot_ltp),
            "spot_source": spot_source,
            "spot_candle_timestamp": spot_candle_timestamp,
            "expiry": expiry,
            "range_points": _number(range_points),
            "lower_strike": _number(lower),
            "upper_strike": _number(upper),
            "start_time": session_start.isoformat(),
            "end_time": spot_candle_timestamp,
            "generated_at": generated_at.astimezone(IST).isoformat(),
            "total_instruments": len(instruments),
        },
        "instruments": instruments,
        "data_quality": {
            "status": status,
            "quote_failed_batches": len(quote_errors),
            "greeks_failed_batches": len(greek_errors),
            "missing_quote_instruments": sorted(set(missing_quotes)),
            "missing_greeks_instruments": sorted(set(missing_greeks)),
            "errors": quote_errors + greek_errors,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Return index option instruments with live market quotes and provider Greeks."
    )
    parser.add_argument("--index", required=True, help="Index name or configured Upstox instrument key.")
    parser.add_argument("--expiry", default=None, help="nearest (default), an Upstox expiry alias, or YYYY-MM-DD.")
    parser.add_argument("--range", dest="range_points", type=float, default=None, help="Spot range in points; overrides configured default.")
    args = parser.parse_args()

    try:
        config_map = load_index_config()
        requested_index = args.index.strip()
        index_name = requested_index.upper()
        if index_name in config_map:
            config = config_map[index_name]
        else:
            matched = next(
                ((name, item) for name, item in config_map.items()
                 if str(item.get("instrument_key", "")).casefold() == requested_index.casefold()),
                None,
            )
            if matched is None:
                raise ValueError(
                    f"Unsupported index '{requested_index}'. Use a configured index name "
                    f"or instrument key: {', '.join(sorted(config_map))}."
                )
            index_name, config = matched

        range_points = args.range_points if args.range_points is not None else float(config["range_points"])
        if range_points <= 0:
            raise ValueError("--range must be greater than zero.")
        expiry_selector = (args.expiry or "nearest").strip()
        if expiry_selector.casefold() not in {
            "nearest", "current_week", "next_week", "far_week",
            "current_month", "next_month", "far_month",
        } and parse_expiry(expiry_selector) is None:
            raise ValueError("--expiry must be nearest, a supported Upstox expiry alias, or YYYY-MM-DD.")

        token = os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
        if not token:
            raise RuntimeError("UPSTOX_ACCESS_TOKEN was not provided by the AlgoAI token manager.")

        spot_candle_timestamp, spot, spot_source = fetch_latest_intraday_candle(
            config["instrument_key"], token
        )
        contracts = fetch_option_contracts(config["instrument_key"], token, expiry_selector)
        expiry = resolve_expiry(contracts, expiry_selector)
        options = filter_contracts(
            contracts, config["instrument_key"], expiry,
            spot - range_points, spot + range_points,
        )

        instrument_keys = [item["instrument_key"] for item in options] + [config["instrument_key"]]
        quotes, quote_errors = fetch_full_quotes(instrument_keys, token)
        greek_data, greek_errors = fetch_option_greeks(
            [item["instrument_key"] for item in options], token
        )
        result = build_response(
            index_name, config, spot, expiry, range_points, options,
            quotes, greek_data, quote_errors, greek_errors,
            spot_candle_timestamp=spot_candle_timestamp,
            spot_source=spot_source,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
        return 0
    except (requests.exceptions.RequestException, RuntimeError, ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({
            "metadata": {},
            "instruments": [],
            "data_quality": {
                "status": "error",
                "quote_failed_batches": 0,
                "greeks_failed_batches": 0,
                "missing_quote_instruments": [],
                "missing_greeks_instruments": [],
                "errors": [str(exc)[:300]],
            },
        }, indent=2, ensure_ascii=False))
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
