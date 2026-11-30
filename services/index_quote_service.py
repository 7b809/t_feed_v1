"""Standalone current-spot quote service for supported index instruments."""
from __future__ import annotations
import math
from typing import Any
import upstox_client
from upstox_client.rest import ApiException
from core.logger import get_logger
from core.upstox_errors import parse_api_exception
from services.index_registry import resolve_index
from services.index_service_errors import IndexSignalServiceError
from services.index_strike_service import normalize_index_strike
from services.upstox_client_factory import get_upstox_api_client

logger = get_logger(__file__)

def _to_dict(response: Any) -> dict[str, Any]:
    if isinstance(response, dict):
        return response
    if hasattr(response, "to_dict"):
        value = response.to_dict()
        return value if isinstance(value, dict) else {}
    return {}

def get_index_spot_quote(underlying_key: str | None = None) -> dict[str, Any]:
    """Fetch the latest index LTP using Upstox MarketQuoteApi.ltp."""
    try:
        index = resolve_index(underlying_key)
    except ValueError as exc:
        raise IndexSignalServiceError(str(exc), status_code=422, step="INDEX_VALIDATION") from None
    try:
        client = get_upstox_api_client()
        quote_api = upstox_client.MarketQuoteApi(client)
        response = quote_api.ltp(symbol=index["underlying_key"], api_version="2.0")
        payload = _to_dict(response)
    except ApiException as exc:
        error = parse_api_exception(exc)
        logger.warning("Index spot quote failed | index=%s | code=%s | upstream_http=%s", index["underlying_symbol"], error.get("error_code"), error.get("http_status"))
        raise IndexSignalServiceError(error.get("message") or "Upstox rejected the index quote request.", status_code=error.get("http_status") or 502, step="INDEX_QUOTE", details={"upstream_error": error}) from None
    except Exception as exc:
        logger.exception("Could not fetch index spot quote | index=%s", index["underlying_symbol"])
        raise IndexSignalServiceError("Could not retrieve the current index spot quote.", status_code=503, step="INDEX_QUOTE", details={"reason": type(exc).__name__}) from None

    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
    quote = data.get(index["underlying_key"])
    if not isinstance(quote, dict) and len(data) == 1:
        quote = next(iter(data.values()))
    if not isinstance(quote, dict):
        raise IndexSignalServiceError("Upstox returned no quote for the requested index.", status_code=502, step="INDEX_QUOTE", details={"underlying_key": index["underlying_key"]})
    try:
        last_price = float(quote.get("last_price"))
    except (TypeError, ValueError):
        last_price = float("nan")
    if not math.isfinite(last_price) or last_price <= 0:
        raise IndexSignalServiceError("Upstox returned an invalid index last_price.", status_code=502, step="INDEX_QUOTE", details={"underlying_key": index["underlying_key"]})
    strike = normalize_index_strike(index["underlying_key"], last_price)
    return {
        "status": "SUCCESS",
        "source": "upstox_market_quote_ltp",
        "underlying_key": index["underlying_key"],
        "underlying_symbol": index["underlying_symbol"],
        "exchange": index["exchange"],
        "segment": index["segment"],
        "last_price": last_price,
        "normalized_strike": strike["normalized_strike"],
        "strike_step": strike["strike_step"],
        "quote_timestamp": quote.get("timestamp") or quote.get("last_trade_time") or quote.get("last_trade_time_utc"),
    }
