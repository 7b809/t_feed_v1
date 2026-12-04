"""Independent, read-only Upstox V3 spot quote validation."""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any

import requests

LTP_V3_URL = "https://api.upstox.com/v3/market-quote/ltp"
OHLC_V3_URL = "https://api.upstox.com/v3/market-quote/ohlc"
REQUEST_TIMEOUT_SECONDS = 10
CANDLE_MAX_AGE_SECONDS = 180
LTP_TOLERANCE_PCT = 0.02
PREVIOUS_CLOSE_TOLERANCE_PCT = 0.0001


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _instrument_quote(data: Any, instrument_key: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    aliases = {instrument_key, instrument_key.replace("|", ":")}
    for key, value in data.items():
        if key in aliases and isinstance(value, dict):
            return value
    # Both calls request exactly one instrument; tolerate Upstox's display-key format.
    if len(data) == 1:
        value = next(iter(data.values()))
        return value if isinstance(value, dict) else {}
    return {}


def _get_json(url: str, params: dict[str, str], token: str) -> dict[str, Any]:
    response = requests.get(
        url,
        params=params,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("status") not in (None, "success"):
        raise ValueError("Upstox returned an unsuccessful or invalid JSON response.")
    return payload


def _close_enough(left: float | None, right: float | None, tolerance_pct: float) -> bool | None:
    if left is None or right is None or right == 0:
        return None
    tolerance = max(0.05, abs(right) * tolerance_pct / 100.0)
    return abs(left - right) <= tolerance


def _valid_ohlc(candle: dict[str, Any]) -> bool | None:
    values = {key: _number(candle.get(key)) for key in ("open", "high", "low", "close")}
    if any(value is None for value in values.values()):
        return None
    return (
        values["low"] <= values["open"] <= values["high"]
        and values["low"] <= values["close"] <= values["high"]
    )


def _candle_age_seconds(timestamp: Any, now: datetime) -> float | None:
    raw = _number(timestamp)
    if raw is None or raw <= 0:
        return None
    # Upstox OHLC quote timestamps are Unix epoch milliseconds.
    try:
        candle_time = datetime.fromtimestamp(raw / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return (now - candle_time).total_seconds()


def _price_inside_candle(price: float | None, candle: dict[str, Any] | None) -> bool | None:
    if price is None or not isinstance(candle, dict):
        return None
    low, high = _number(candle.get("low")), _number(candle.get("high"))
    if low is None or high is None:
        return None
    tolerance = max(0.05, abs(price) * LTP_TOLERANCE_PCT / 100.0)
    return low - tolerance <= price <= high + tolerance


def _unavailable(instrument_key: str, warnings: list[str]) -> dict[str, Any]:
    return {
        "status": "UNAVAILABLE",
        "validated": False,
        "instrument_key": instrument_key,
        "sources": {
            "option_chain": {"ltp": None, "previous_close": None},
            "upstox_ltp_v3": {"last_price": None, "previous_close": None, "volume": None, "ltq": None},
            "upstox_ohlc_v3_i1": {"last_price": None, "live_ohlc": None, "prev_ohlc": None},
        },
        "calculated": {"session_change_pct": None, "candle_age_seconds": None},
        "checks": {
            "ltp_available": False, "previous_close_available": False,
            "chain_ltp_matches": None, "chain_previous_close_matches": None,
            "ltp_matches_ohlc_last_price": None, "live_ohlc_valid": None,
            "candle_fresh": None,
            "ltp_inside_live_ohlc_range": None,
        },
        "warnings": warnings,
    }


def validate_spot_data(
    instrument_key: str,
    option_chain_spot: float | None,
    option_chain_session: dict[str, Any] | None,
    token: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compare option-chain spot with independent V3 LTP and current I1 OHLC."""
    warnings: list[str] = []
    session = option_chain_session if isinstance(option_chain_session, dict) else {}
    chain_ltp = _number(option_chain_spot)
    chain_previous_close = _number(session.get("prev_close"))
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)

    try:
        ltp_payload = _get_json(LTP_V3_URL, {"instrument_key": instrument_key}, token)
        ltp_quote = _instrument_quote(ltp_payload.get("data"), instrument_key)
    except (requests.exceptions.RequestException, ValueError, KeyError) as exc:
        warnings.append(f"Upstox V3 LTP request failed: {exc}")
        result = _unavailable(instrument_key, warnings)
        result["sources"]["option_chain"] = {
            "ltp": chain_ltp, "previous_close": chain_previous_close,
        }
        return result

    ltp = _number(ltp_quote.get("last_price"))
    previous_close = _number(ltp_quote.get("cp"))
    if ltp is None or ltp <= 0:
        warnings.append("Upstox V3 LTP response did not contain a valid last_price.")
    if previous_close is None or previous_close <= 0:
        warnings.append("Upstox V3 LTP response did not contain a valid previous-day close (cp).")

    try:
        ohlc_payload = _get_json(
            OHLC_V3_URL,
            {"instrument_key": instrument_key, "interval": "I1"},
            token,
        )
        ohlc_quote = _instrument_quote(ohlc_payload.get("data"), instrument_key)
    except (requests.exceptions.RequestException, ValueError, KeyError) as exc:
        warnings.append(f"Upstox V3 one-minute OHLC request failed: {exc}")
        result = _unavailable(instrument_key, warnings)
        result["sources"]["option_chain"] = {
            "ltp": chain_ltp, "previous_close": chain_previous_close,
        }
        result["sources"]["upstox_ltp_v3"] = {
            "last_price": ltp, "previous_close": previous_close,
            "volume": _number(ltp_quote.get("volume")), "ltq": _number(ltp_quote.get("ltq")),
        }
        result["checks"]["ltp_available"] = ltp is not None and ltp > 0
        result["checks"]["previous_close_available"] = previous_close is not None and previous_close > 0
        return result

    live_ohlc = ohlc_quote.get("live_ohlc")
    prev_ohlc = ohlc_quote.get("prev_ohlc")
    live_ohlc = live_ohlc if isinstance(live_ohlc, dict) else None
    prev_ohlc = prev_ohlc if isinstance(prev_ohlc, dict) else None
    ohlc_ltp = _number(ohlc_quote.get("last_price"))
    ltp_available = ltp is not None and ltp > 0
    previous_close_available = previous_close is not None and previous_close > 0
    chain_ltp_match = _close_enough(chain_ltp, ltp, LTP_TOLERANCE_PCT)
    chain_close_match = _close_enough(
        chain_previous_close, previous_close, PREVIOUS_CLOSE_TOLERANCE_PCT
    )
    ltp_ohlc_match = _close_enough(ltp, ohlc_ltp, LTP_TOLERANCE_PCT)
    ohlc_valid = _valid_ohlc(live_ohlc) if live_ohlc is not None else None
    candle_age = _candle_age_seconds(live_ohlc.get("ts"), current_time) if live_ohlc else None
    candle_fresh = candle_age is not None and -30.0 <= candle_age <= CANDLE_MAX_AGE_SECONDS
    ltp_inside_candle = _price_inside_candle(ltp, live_ohlc)

    if chain_ltp_match is False:
        warnings.append("Option-chain spot LTP differs from independent Upstox V3 LTP.")
    elif chain_ltp_match is None:
        warnings.append("Option-chain or Upstox V3 LTP is unavailable; LTP agreement could not be checked.")
    if chain_close_match is False:
        warnings.append("Option-chain previous close differs from Upstox V3 previous-day close (cp).")
    elif chain_close_match is None:
        warnings.append("Previous-close agreement could not be checked because one source is unavailable.")
    if ltp_ohlc_match is False:
        warnings.append("Upstox V3 LTP differs from the V3 OHLC quote last_price.")
    elif ltp_ohlc_match is None:
        warnings.append("V3 OHLC quote last_price is unavailable; LTP/OHLC agreement could not be checked.")
    if ohlc_valid is False:
        warnings.append("The current one-minute OHLC values violate OHLC price bounds.")
    elif ohlc_valid is None:
        warnings.append("The current one-minute OHLC candle is unavailable or incomplete.")
    if candle_fresh is False:
        warnings.append("The current one-minute OHLC candle is missing a timestamp, is future-dated, or is older than 180 seconds.")
    if ltp_inside_candle is False:
        warnings.append("Upstox V3 LTP is outside the current one-minute OHLC high/low range.")

    checks = {
        "ltp_available": ltp_available,
        "previous_close_available": previous_close_available,
        "chain_ltp_matches": chain_ltp_match,
        "chain_previous_close_matches": chain_close_match,
        "ltp_matches_ohlc_last_price": ltp_ohlc_match,
        "live_ohlc_valid": ohlc_valid,
        "ltp_inside_live_ohlc_range": ltp_inside_candle,
        "candle_fresh": candle_fresh,
    }
    # V3 LTP's cp is the independent previous-day-close reference used for
    # session-change calculations. The legacy option-chain previous-close
    # field is diagnostic only: it may be absent or incorrectly mapped (for
    # example, equal to the current LTP). Preserve that discrepancy as a
    # warning, but do not discard otherwise-consistent V3 LTP + I1 OHLC data.
    validated = (
        ltp_available
        and previous_close_available
        and chain_ltp_match is True
        and ltp_ohlc_match is True
        and ohlc_valid is True
        and ltp_inside_candle is True
        and candle_fresh is True
    )
    if validated:
        status = "OK"
    elif not ltp_available or not previous_close_available or live_ohlc is None:
        status = "UNAVAILABLE"
    else:
        status = "WARNING"

    change_pct = (
        (ltp - previous_close) / previous_close * 100.0
        if ltp_available and previous_close_available else None
    )
    return {
        "status": status,
        "validated": validated,
        "instrument_key": instrument_key,
        "sources": {
            "option_chain": {"ltp": chain_ltp, "previous_close": chain_previous_close},
            "upstox_ltp_v3": {
                "last_price": ltp, "previous_close": previous_close,
                "volume": _number(ltp_quote.get("volume")),
                "ltq": _number(ltp_quote.get("ltq")),
            },
            "upstox_ohlc_v3_i1": {
                "last_price": ohlc_ltp, "live_ohlc": live_ohlc, "prev_ohlc": prev_ohlc,
            },
        },
        "calculated": {
            "session_change_pct": round(change_pct, 6) if change_pct is not None else None,
            "candle_age_seconds": round(candle_age, 2) if candle_age is not None else None,
        },
        "checks": checks,
        "warnings": warnings,
    }
