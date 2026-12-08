"""Official Upstox SDK-backed GTT cancellation service.

Single and bulk cancellation share the generated Upstox OrderApiV3 client.
Only explicitly supplied GTT IDs are cancelled; this service never exits positions.
"""
from __future__ import annotations

import json
from typing import Any

import upstox_client
from upstox_client.rest import ApiException

from core.config import GTT_CANCEL_ENABLED, ORDERFLOW_CLEANUP_ENABLED, UPSTOX_SANDBOX
from core.logger import get_logger
from core.token_service import fetch_access_token
from repositories.order_repository import OrderRepository, now_iso
from services.gtt_service import GTTServiceError

logger = get_logger(__file__)
_MAX_BULK_GTT_IDS = 20


def _validate_gtt_id(gtt_order_id: str) -> str:
    value = str(gtt_order_id or "").strip()
    suffix = value[4:] if value.startswith("GTT-") else ""
    if not (8 <= len(value) <= 80) or not suffix or not suffix.replace("-", "").isalnum():
        raise GTTServiceError("Invalid GTT order ID. Expected a GTT- identifier.", status_code=400)
    return value


def _build_order_api() -> Any:
    """Create the official SDK OrderApiV3 client using the stored access token."""
    configuration = upstox_client.Configuration()
    configuration.access_token = fetch_access_token()
    return upstox_client.OrderApiV3(upstox_client.ApiClient(configuration))


def _response_payload(response: Any) -> Any:
    """Convert generated SDK response models into JSON-compatible data."""
    if hasattr(response, "to_dict"):
        return response.to_dict()
    if hasattr(response, "model_dump"):
        return response.model_dump(mode="json")
    if isinstance(response, (dict, list, str, int, float, bool)) or response is None:
        return response
    return str(response)


def _api_error_payload(exc: ApiException) -> dict[str, Any]:
    payload: dict[str, Any] = {"http_status": getattr(exc, "status", None)}
    body = getattr(exc, "body", None)
    if body:
        try:
            decoded = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
            parsed = json.loads(decoded) if isinstance(decoded, str) else decoded
            if isinstance(parsed, dict):
                # Keep the broker's structured error envelope, not SDK headers.
                if "status" in parsed:
                    payload["status"] = parsed["status"]
                if "errors" in parsed:
                    payload["errors"] = parsed["errors"]
                if "data" in parsed:
                    payload["data"] = parsed["data"]
        except (TypeError, ValueError):
            pass
    return payload


def _record_cancel(gtt_order_id: str, broker_response: Any) -> str | None:
    """Persist cancellation acknowledgement without changing broker outcome."""
    try:
        repository = OrderRepository()
        entry = repository.find_order(gtt_order_id)
        if entry:
            events = list(entry.get("events") or [])
            events.append({
                "event_type": "GTT_CANCEL_SUBMITTED",
                "event_time": now_iso(),
                "broker_response": broker_response,
            })
            repository.update_entry(entry["local_id"], {
                "status": "CANCEL_SUBMITTED",
                "last_gtt_cancel_response": broker_response,
                "events": events,
                "last_modified_time": now_iso(),
            }, require_mongo=True)
    except Exception as exc:
        logger.exception("GTT %s cancellation accepted but audit update failed", gtt_order_id)
        return f"Cancellation accepted but audit update failed: {type(exc).__name__}"
    return None


def _cancel_one(api_instance: Any, gtt_order_id: str) -> dict[str, Any]:
    request = upstox_client.GttCancelOrderRequest(gtt_order_id=gtt_order_id)
    try:
        response = api_instance.cancel_gtt_order(body=request)
    except ApiException as exc:
        status = getattr(exc, "status", None)
        logger.warning("Upstox SDK GTT cancellation failed: gtt_order_id=%s http_status=%s",
                       gtt_order_id, status)
        raise GTTServiceError(
            "Upstox rejected or could not confirm GTT cancellation.",
            status_code=502 if status is None or status >= 500 else 409,
            payload=_api_error_payload(exc),
        ) from None
    except Exception as exc:
        # The SDK may raise transport/client exceptions other than ApiException.
        # Do not retry: the broker may have processed the request already.
        logger.exception("GTT cancellation outcome unknown: gtt_order_id=%s error=%s",
                         gtt_order_id, type(exc).__name__)
        raise GTTServiceError(
            "GTT cancellation outcome is unknown; reconcile with Upstox before retrying.",
            status_code=502,
            payload={"error_type": type(exc).__name__},
        ) from None

    broker_payload = _response_payload(response)
    audit_warning = _record_cancel(gtt_order_id, broker_payload)
    return {
        "success": True,
        "gtt_order_id": gtt_order_id,
        "status": "CANCEL_SUBMITTED",
        "broker_response": broker_payload,
        "audit_warning": audit_warning,
    }


def _check_cancellation_enabled(*, cleanup: bool) -> None:
    if cleanup and not ORDERFLOW_CLEANUP_ENABLED:
        raise GTTServiceError(
            "Orderflow GTT cleanup is disabled. Set ORDERFLOW_CLEANUP_ENABLED=true.",
            status_code=403,
        )
    if not cleanup and not GTT_CANCEL_ENABLED:
        raise GTTServiceError(
            "GTT cancellation is disabled. Set GTT_CANCEL_ENABLED=true.",
            status_code=403,
        )
    if UPSTOX_SANDBOX:
        raise GTTServiceError(
            "GTT cancellation requires the live Upstox account.",
            status_code=409,
        )


def cancel_gtt_order(gtt_order_id: str, *, cleanup: bool = False) -> dict[str, Any]:
    """Cancel one untriggered GTT using OrderApiV3.cancel_gtt_order."""
    _check_cancellation_enabled(cleanup=cleanup)
    validated_id = _validate_gtt_id(gtt_order_id)
    api_instance = _build_order_api()
    return _cancel_one(api_instance, validated_id)


def cancel_gtt_orders(gtt_order_ids: list[str]) -> dict[str, Any]:
    """Cancel 1-20 GTT orders sequentially, reporting each broker outcome."""
    _check_cancellation_enabled(cleanup=False)
    ids = list(dict.fromkeys(_validate_gtt_id(value) for value in (gtt_order_ids or [])))
    if not ids or len(ids) > _MAX_BULK_GTT_IDS:
        raise GTTServiceError("Provide between 1 and 20 GTT order IDs.", status_code=400)

    api_instance = _build_order_api()
    results: list[dict[str, Any]] = []
    for gtt_order_id in ids:
        try:
            results.append(_cancel_one(api_instance, gtt_order_id))
        except GTTServiceError as exc:
            results.append({
                "success": False,
                "gtt_order_id": gtt_order_id,
                "status": "ERROR",
                "error": str(exc),
                "broker_error": exc.payload or None,
            })
        except Exception as exc:
            logger.exception("Unexpected GTT SDK cancellation failure for %s", gtt_order_id)
            results.append({
                "success": False,
                "gtt_order_id": gtt_order_id,
                "status": "ERROR",
                "error": f"Unexpected cancellation error: {type(exc).__name__}",
            })

    cancelled = sum(1 for item in results if item.get("success"))
    failed = len(results) - cancelled
    return {
        "success": failed == 0,
        "requested": len(ids),
        "cancelled": cancelled,
        "failed": failed,
        "results": results,
    }
