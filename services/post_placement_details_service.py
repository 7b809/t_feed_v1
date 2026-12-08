"""Post-placement Upstox order and GTT detail lookups.

These lookups are deliberately best-effort: once Upstox accepts a placement,
a subsequent details-fetch failure must not make the caller believe the order
placement itself failed or encourage an unsafe duplicate retry.
"""
from __future__ import annotations

from typing import Any

import upstox_client
from upstox_client.rest import ApiException

from core.config import UPSTOX_HTTP_TIMEOUT_SECONDS, UPSTOX_SANDBOX
from core.token_service import fetch_access_token


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if hasattr(value, "to_dict"):
        try:
            return _plain(value.to_dict())
        except Exception:
            pass
    if hasattr(value, "model_dump"):
        try:
            return _plain(value.model_dump(mode="json"))
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        return {
            str(key): _plain(item)
            for key, item in vars(value).items()
            if not str(key).startswith("_")
        }
    return str(value)


def _new_client() -> upstox_client.ApiClient:
    configuration = upstox_client.Configuration(sandbox=UPSTOX_SANDBOX)
    configuration.access_token = fetch_access_token()
    client = upstox_client.ApiClient(configuration)
    if hasattr(client, "rest_client") and hasattr(client.rest_client, "pool_manager"):
        client.rest_client.pool_manager.connection_pool_kw["timeout"] = (
            UPSTOX_HTTP_TIMEOUT_SECONDS
        )
    return client


def _failure(order_id: str, exc: Exception) -> dict[str, Any]:
    if isinstance(exc, ApiException):
        body = getattr(exc, "body", None)
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        result: dict[str, Any] = {
            "status": "FETCH_FAILED",
            "order_id": order_id,
            "error": getattr(exc, "reason", None) or "Upstox details request failed.",
            "http_status": getattr(exc, "status", None),
        }
        if body:
            result["broker_error"] = str(body)
        return result
    return {
        "status": "FETCH_FAILED",
        "order_id": order_id,
        "error": str(exc),
    }


def fetch_order_details(order_id: str) -> dict[str, Any]:
    """Fetch the current regular-order status using Upstox OrderApi V2."""
    clean_id = str(order_id or "").strip()
    if not clean_id:
        return {"status": "FETCH_FAILED", "order_id": clean_id, "error": "order_id is required"}
    try:
        response = upstox_client.OrderApi(_new_client()).get_order_status(
            order_id=clean_id
        )
        return {
            "status": "FETCHED",
            "order_id": clean_id,
            "response": _plain(response),
        }
    except Exception as exc:
        return _failure(clean_id, exc)


def fetch_gtt_order_details(gtt_order_id: str) -> dict[str, Any]:
    """Fetch current GTT rules/details using the official Upstox OrderApiV3 SDK."""
    clean_id = str(gtt_order_id or "").strip()
    if not clean_id:
        return {
            "status": "FETCH_FAILED",
            "gtt_order_id": clean_id,
            "error": "gtt_order_id is required",
        }
    if not clean_id.startswith("GTT-"):
        return {
            "status": "FETCH_FAILED",
            "gtt_order_id": clean_id,
            "error": "Invalid GTT order ID.",
        }
    try:
        response = upstox_client.OrderApiV3(_new_client()).get_gtt_order_details(
            gtt_order_id=clean_id
        )
        return {
            "status": "FETCHED",
            "gtt_order_id": clean_id,
            "response": _plain(response),
        }
    except Exception as exc:
        result = _failure(clean_id, exc)
        result["gtt_order_id"] = result.pop("order_id")
        return result
