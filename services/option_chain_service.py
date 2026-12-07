"""Native Upstox option-chain data collection.

All Upstox HTTP/SDK calls live here. This module returns raw, normalized data;
market-change detection and analysis snapshot construction belong to adapter.py.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

import requests
import upstox_client
from upstox_client.rest import ApiException

from config import settings
from core.logger import get_logger
from core.token_service import fetch_access_token

IST = ZoneInfo("Asia/Kolkata")
logger = get_logger(__name__)
EXPIRY_URL = "https://api.upstox.com/v2/option/contract"


def _plain(value: Any) -> Any:
    """Convert SDK models recursively into JSON-compatible Python values."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    converter = getattr(value, "to_dict", None)
    if callable(converter):
        try:
            return _plain(converter())
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        return {
            str(key): _plain(item)
            for key, item in vars(value).items()
            if not str(key).startswith("_")
        }
    return str(value)


def _sdk_client(token: str):
    configuration = upstox_client.Configuration()
    configuration.access_token = token
    return upstox_client.ApiClient(configuration)


def get_expiries(instrument_key: str, access_token: str) -> list[str]:
    """Fetch sorted upcoming expiry dates using the Upstox contracts endpoint."""
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }
    try:
        response = requests.get(
            EXPIRY_URL,
            headers=headers,
            params={"instrument_key": instrument_key},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("status") != "success":
            logger.warning("Expiry endpoint returned an unsuccessful status")
            return []

        expiries = set()
        for contract in payload.get("data") or []:
            raw_expiry = str(contract.get("expiry") or "").strip()[:10]
            try:
                parsed = datetime.strptime(raw_expiry, "%Y-%m-%d").date()
                expiries.add(parsed)
            except ValueError:
                continue

        if not expiries:
            logger.warning("No valid option expiry dates returned for %s", instrument_key)
            return []

        today_ist = datetime.now(IST).date()
        upcoming = sorted(expiry for expiry in expiries if expiry >= today_ist)
        selected = upcoming if upcoming else sorted(expiries)
        return [expiry.isoformat() for expiry in selected]
    except requests.exceptions.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", "unknown")
        logger.error("Upstox expiry request failed (HTTP status=%s)", status)
        return []
    except requests.exceptions.RequestException as exc:
        logger.error("Upstox expiry request failed (%s)", type(exc).__name__)
        return []
    except (ValueError, TypeError) as exc:
        logger.error("Invalid expiry response (%s)", type(exc).__name__)
        return []


def get_last_price(instrument_key: str, access_token: str) -> float | None:
    """Fetch the underlying LTP from Upstox MarketQuoteV3Api."""
    try:
        api = upstox_client.MarketQuoteV3Api(_sdk_client(access_token))
        payload = _plain(api.get_ltp(instrument_key=instrument_key))
        data = payload.get("data") or {}
        key = instrument_key.replace("|", ":")
        quote = data.get(key)
        if quote is None and len(data) == 1:
            quote = next(iter(data.values()))
        price = (quote or {}).get("last_price")
        return float(price) if price is not None else None
    except ApiException as exc:
        logger.error(
            "Upstox LTP request failed (HTTP status=%s)",
            getattr(exc, "status", "unknown"),
        )
        return None
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        logger.error("Unexpected LTP response shape (%s)", type(exc).__name__)
        return None
    except Exception as exc:
        logger.error("LTP retrieval failed (%s)", type(exc).__name__)
        return None


def get_option_chain(
    instrument_key: str,
    expiry: str,
    spot_price: float,
    access_token: str,
    strike_range: int,
) -> list[dict]:
    """Fetch and filter option-chain strikes around the current spot price."""
    try:
        api = upstox_client.OptionsApi(_sdk_client(access_token))
        payload = _plain(
            api.get_put_call_option_chain(instrument_key, str(expiry))
        )
        if payload.get("status") != "success":
            logger.warning("Option-chain endpoint returned an unsuccessful status")
            return []

        lower = spot_price - strike_range
        upper = spot_price + strike_range
        filtered = []
        for row in payload.get("data") or []:
            try:
                strike = float(row.get("strike_price"))
            except (TypeError, ValueError):
                continue
            if lower <= strike <= upper:
                filtered.append(row)

        filtered.sort(key=lambda row: float(row["strike_price"]))
        logger.debug(
            "Option chain fetched: expiry=%s rows=%s filtered_rows=%s",
            expiry,
            len(payload.get("data") or []),
            len(filtered),
        )
        return filtered
    except ApiException as exc:
        logger.error(
            "Upstox option-chain request failed (HTTP status=%s)",
            getattr(exc, "status", "unknown"),
        )
        return []
    except Exception as exc:
        logger.error("Option-chain retrieval failed (%s)", type(exc).__name__)
        return []


def get_filtered_option_chain(
    instrument_key: str | None = None,
    strike_range: int | None = None,
) -> dict:
    """Fetch token, spot, expiries and nearest-expiry filtered option chain."""
    instrument_key = instrument_key or settings.instrument_key
    strike_range = settings.strike_range if strike_range is None else strike_range
    result = {
        "status": "error",
        "instrument_key": instrument_key,
        "last_price": None,
        "expiries": [],
        "nearest_expiry": None,
        "strike_range": strike_range,
        "lower_bound": None,
        "upper_bound": None,
        "option_chain": [],
        "error": None,
    }

    try:
        # Deliberately fetched per cycle so token rotation in MongoDB is picked up.
        token = fetch_access_token()
    except Exception as exc:
        result["error"] = str(exc)
        logger.error("Unable to obtain Upstox access token: %s", exc)
        return result

    last_price = get_last_price(instrument_key, token)
    result["last_price"] = last_price
    expiries = get_expiries(instrument_key, token)
    result["expiries"] = expiries
    result["nearest_expiry"] = expiries[0] if expiries else None

    if last_price is None:
        result["error"] = "Unable to retrieve the underlying last traded price"
        return result
    if not expiries:
        result["error"] = "No valid option expiry was returned"
        return result

    spot = float(last_price)
    result["lower_bound"] = spot - strike_range
    result["upper_bound"] = spot + strike_range
    chain = get_option_chain(
        instrument_key=instrument_key,
        expiry=expiries[0],
        spot_price=spot,
        access_token=token,
        strike_range=strike_range,
    )
    if not chain:
        result["error"] = "Option-chain endpoint returned no matching strikes"
        return result

    result["option_chain"] = chain
    result["status"] = "ok"
    logger.info(
        "Upstox market data collected: instrument=%s expiry=%s spot=%.2f strikes=%s",
        instrument_key,
        expiries[0],
        spot,
        len(chain),
    )
    return result
