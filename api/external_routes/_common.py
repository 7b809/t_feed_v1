"""Shared helpers for external API routes.

Centralises service-result error handling and sanitizes broker payloads before
they leave the external API surface. Internal API and persistence payloads are
not modified.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from core.logger import get_logger
from core.upstox_errors import parse_api_exception

logger = get_logger(__file__)

_DEFAULT_FAILURE_STATUS = 502  # Bad Gateway for opaque service-level failures

# Broker/account metadata that is not needed by external API consumers.
_EXTERNAL_PRIVATE_ORDER_FIELDS = {
    "placed_by",
    "order_ref_id",
    "guid",
    "status_message_raw",
}


def sanitize_external_payload(value: Any) -> Any:
    """Return a recursively sanitized external response.

    Regular order-detail wrappers are reduced to the stable, frontend-facing
    fields used by the order UI. Other payload structures (including GTT
    lifecycle data) retain their shape, with private broker metadata removed.
    This function only builds a response copy; it never mutates service data.
    """
    if isinstance(value, list):
        return [sanitize_external_payload(item) for item in value]

    if not isinstance(value, dict):
        return value

    # Flatten the wrapper returned by fetch_order_details() to the compact
    # contract consumed by external clients.
    response = value.get("response")
    data = response.get("data") if isinstance(response, dict) else None
    if (
        str(value.get("status") or "").upper() == "FETCHED"
        and value.get("order_id")
        and isinstance(data, dict)
    ):
        candidates = {
            "order_id": value.get("order_id") or data.get("order_id"),
            "status": data.get("status"),
            "instrument_token": data.get("instrument_token"),
            "trading_symbol": data.get("trading_symbol") or data.get("tradingsymbol"),
            "transaction_type": data.get("transaction_type"),
            "quantity": data.get("quantity"),
            "average_price": data.get("average_price"),
            "filled_quantity": data.get("filled_quantity"),
            "pending_quantity": data.get("pending_quantity"),
            "status_message": data.get("status_message"),
            "tag": data.get("tag"),
        }
        return {
            key: sanitize_external_payload(item)
            for key, item in candidates.items()
            if item is not None
        }

    sanitized: dict[str, Any] = {}
    for key, item in value.items():
        if str(key).lower() in _EXTERNAL_PRIVATE_ORDER_FIELDS:
            continue
        sanitized[key] = sanitize_external_payload(item)
    return sanitized


def _extract_http_status(result: dict[str, Any], default: int = _DEFAULT_FAILURE_STATUS) -> int:
    error = result.get("error")
    if not isinstance(error, dict):
        return default
    status = error.get("http_status")
    if isinstance(status, int) and 100 <= status < 600:
        return status
    return default


def _build_error_detail(result: dict[str, Any], action: str) -> dict[str, Any]:
    error = result.get("error") or {}
    if not isinstance(error, dict):
        error = {"message": str(error) if error else "Unknown error."}

    return {
        "error": error.get("message") or error.get("title") or "Request failed.",
        "code": error.get("error_code") or "UNKNOWN",
        "category": error.get("category"),
        "title": error.get("title"),
        "step": result.get("step"),
        "property_path": error.get("property_path"),
        "invalid_value": error.get("invalid_value"),
        "remediation": error.get("remediation"),
        "broker_http_status": error.get("http_status"),
        "context": result.get("context"),
        "action": action,
    }


def raise_from_service_result(
    result: Any,
    *,
    action: str,
    accepted_statuses: tuple[str, ...] = (),
) -> None:
    """
    Inspect a sandbox-service result and raise an HTTPException for failures.

    SUCCESS and PARTIAL_SUCCESS always pass through unchanged. Routes may add
    endpoint-specific non-error outcomes (for example PREVIEW and NO_MATCHES)
    through accepted_statuses. FAILED and every unrecognized status raise
    with the broker HTTP status when available, falling back to 502 for
    opaque service-level failures.
    """
    if not isinstance(result, dict):
        raise HTTPException(
            status_code=500,
            detail={
                "error": f"Invalid service response for {action}.",
                "code": "INVALID_SERVICE_RESPONSE",
                "action": action,
            },
        )

    status = str(result.get("status") or "").upper()
    pass_through_statuses = {"SUCCESS", "PARTIAL_SUCCESS"}
    pass_through_statuses.update(
        str(value).upper() for value in accepted_statuses if value
    )
    if status in pass_through_statuses:
        return

    http_status = _extract_http_status(result)
    detail = _build_error_detail(result, action)

    logger.warning(
        "Service %s returned %s | code=%s | step=%s | http=%s",
        action, status or "FAILED", detail.get("code"), detail.get("step"), http_status,
    )
    raise HTTPException(status_code=http_status, detail=detail)


def handle_api_exception(exc: Exception, *, action: str) -> None:
    """Convert an exception raised inside a legacy route into an HTTPException."""
    error = parse_api_exception(exc)
    http_status = error.get("http_status") or 500

    logger.exception("Legacy route %s raised %s", action, type(exc).__name__)
    raise HTTPException(
        status_code=http_status,
        detail={
            "error": error.get("message") or str(exc),
            "code": error.get("error_code") or "UNKNOWN",
            "category": error.get("category"),
            "title": error.get("title"),
            "remediation": error.get("remediation"),
            "action": action,
        },
    )
