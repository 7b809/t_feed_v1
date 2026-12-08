"""Order-ID-based lot partial exits using Upstox positions and Place Order V3.

The service deliberately does not use tags and does not call the existing
full-exit endpoints. An instrument/product lock is retained while an exit
order is pending or its broker outcome cannot be confirmed.
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import upstox_client
from pymongo.errors import DuplicateKeyError

from core.config import TIMEZONE, TRADING_ENABLED, UPSTOX_SANDBOX
from core.logger import get_logger
from core.mongo_client import get_mongo_db
from core.token_service import fetch_access_token
from models.order_models import PartialExitRequest
from sandbox_services.lot_size_resolver import resolve_lot_size

logger = get_logger(__file__)
_TZ = ZoneInfo(TIMEZONE)
_LOCAL_LOCK = threading.RLock()
_AUDIT_COLLECTION = "partial_exit_executions"
_LOCK_COLLECTION = "partial_exit_locks"
_TERMINAL = {"complete", "rejected", "cancelled", "cancelled_partially", "expired", "failed"}


class PartialExitError(ValueError):
    """A partial exit was rejected or could not safely be submitted."""

    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _now() -> str:
    return datetime.now(_TZ).isoformat()


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if hasattr(value, "to_dict"):
        try:
            return _plain(value.to_dict())
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        return {str(k): _plain(v) for k, v in vars(value).items() if not str(k).startswith("_")}
    return str(value)


def _data(value: Any) -> dict:
    raw = _plain(value)
    if not isinstance(raw, dict):
        raise PartialExitError("Upstox returned an invalid response.", status_code=502)
    data = raw.get("data")
    return data if isinstance(data, dict) else raw


def _client():
    config = upstox_client.Configuration(sandbox=UPSTOX_SANDBOX)
    config.access_token = fetch_access_token()
    client = upstox_client.ApiClient(config)
    if hasattr(client, "rest_client") and hasattr(client.rest_client, "pool_manager"):
        from core.config import UPSTOX_HTTP_TIMEOUT_SECONDS
        client.rest_client.pool_manager.connection_pool_kw["timeout"] = UPSTOX_HTTP_TIMEOUT_SECONDS
    return client


def _get_original_order(order_api, order_id: str) -> dict:
    try:
        details = _data(order_api.get_order_status(order_id=order_id))
    except Exception as exc:
        logger.exception("Could not fetch original order details: %s", order_id)
        raise PartialExitError(
            "Could not verify the original order with Upstox. No exit order was placed.",
            status_code=502,
        ) from exc
    if not details.get("instrument_token") or not details.get("product"):
        raise PartialExitError("Original order details do not contain instrument_token and product.")
    original_status = str(details.get("status") or "").lower()
    if original_status not in {"complete", "cancelled_partially"} or int(details.get("pending_quantity") or 0) > 0:
        raise PartialExitError(
            "The original order must be fully executed or have its unfilled remainder cancelled before a partial exit."
        )
    if int(details.get("filled_quantity") or 0) <= 0:
        raise PartialExitError("The original order has no filled quantity to exit.")
    return details


def _get_positions(portfolio_api) -> list[dict]:
    try:
        response = _plain(portfolio_api.get_positions("2.0"))
    except Exception as exc:
        logger.exception("Could not fetch current Upstox positions")
        raise PartialExitError(
            "Could not verify current Upstox positions. No exit order was placed.",
            status_code=502,
        ) from exc
    if not isinstance(response, dict) or str(response.get("status") or "").lower() != "success":
        raise PartialExitError("Upstox returned an invalid positions response.", status_code=502)
    rows = response.get("data")
    if not isinstance(rows, list):
        raise PartialExitError("Upstox positions response did not contain a data list.", status_code=502)
    return [row for row in rows if isinstance(row, dict)]


def _find_position(rows: list[dict], instrument_token: str, product: str) -> dict:
    matches = [
        row for row in rows
        if unquote(str(row.get("instrument_token") or "")).strip() == instrument_token
        and str(row.get("product") or "").upper() == product.upper()
    ]
    if len(matches) != 1:
        raise PartialExitError(
            "Could not identify exactly one current position for the original order's instrument and product."
        )
    return matches[0]


def _pending_exit_quantity(order_api, instrument_token: str, product: str, exit_side: str) -> int:
    """Reserve quantity already committed to open opposite-side broker orders."""
    try:
        response = _plain(order_api.get_order_book("2.0"))
    except Exception as exc:
        logger.exception("Could not inspect broker order book before partial exit")
        raise PartialExitError(
            "Could not check for existing pending orders. No partial exit was placed.",
            status_code=502,
        ) from exc
    if not isinstance(response, dict) or str(response.get("status") or "").lower() != "success":
        raise PartialExitError("Upstox returned an invalid order-book response.", status_code=502)
    rows = response.get("data")
    if not isinstance(rows, list):
        raise PartialExitError("Upstox order book did not contain an order list.", status_code=502)
    pending_total = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        if unquote(str(row.get("instrument_token") or "")).strip() != instrument_token:
            continue
        if str(row.get("product") or "").upper() != product:
            continue
        if str(row.get("transaction_type") or "").upper() != exit_side:
            continue
        status = str(row.get("status") or "").lower()
        if status in _TERMINAL:
            continue
        try:
            pending = int(row.get("pending_quantity") or 0)
        except (TypeError, ValueError):
            pending = 0
        if pending <= 0:
            try:
                pending = max(0, int(row.get("quantity") or 0) - int(row.get("filled_quantity") or 0))
            except (TypeError, ValueError):
                pending = 0
        pending_total += pending
    return pending_total


def _reconcile_existing_lock(locks, audit, lock_id: str, order_api, portfolio_api) -> bool:
    """Release a retained lock only after Upstox confirms its exit order is terminal."""
    lock = locks.find_one({"_id": lock_id})
    if not lock:
        return True
    record = audit.find_one({"_id": lock.get("partial_exit_id")})
    exit_order_id = (record or {}).get("exit_order_id")
    if not exit_order_id:
        return False
    try:
        details = _data(order_api.get_order_status(order_id=exit_order_id))
    except Exception:
        logger.exception("Could not reconcile retained partial-exit lock for %s", exit_order_id)
        return False
    broker_status = str(details.get("status") or "").lower()
    if broker_status not in _TERMINAL:
        return False
    update = {
        "broker_status": broker_status,
        "filled_quantity": int(details.get("filled_quantity") or 0),
        "pending_quantity": int(details.get("pending_quantity") or 0),
        "order_details": details,
        "status": (
            "COMPLETED" if broker_status == "complete"
            else "REJECTED" if broker_status in {"rejected", "failed"}
            else "PARTIALLY_FILLED" if int(details.get("filled_quantity") or 0) > 0
            else broker_status.upper()
        ),
        "last_modified_time": _now(),
        "lock_retained": False,
    }
    if record:
        try:
            position = _find_position(
                _get_positions(portfolio_api),
                str(record.get("instrument_token") or ""),
                str(record.get("product") or ""),
            )
            update["remaining_quantity"] = int(position.get("quantity") or 0)
        except Exception:
            logger.exception("Could not refresh position while reconciling partial exit %s", exit_order_id)
    audit.update_one({"_id": lock.get("partial_exit_id")}, {"$set": update})
    locks.delete_one({"_id": lock_id, "partial_exit_id": lock.get("partial_exit_id")})
    return True


def _prior_filled_exits(audit, original_order_id: str) -> int:
    total = 0
    for row in audit.find({"original_order_id": original_order_id}):
        try:
            total += max(0, int(row.get("filled_quantity") or 0))
        except (TypeError, ValueError):
            continue
    return total


def execute_partial_exit(request: PartialExitRequest) -> dict:
    """Exit N lots from the position associated with one original order ID."""
    if not TRADING_ENABLED:
        raise PartialExitError("Order execution is disabled (TRADING_ENABLED=false).", status_code=403)
    if UPSTOX_SANDBOX:
        raise PartialExitError(
            "Lot-based partial exits currently require the live Upstox order and portfolio APIs.",
            status_code=409,
        )

    order_id = request.order_id.strip()
    if not order_id:
        raise PartialExitError("order_id is required.")

    client = _client()
    order_api = upstox_client.OrderApi(client)
    order_v3 = upstox_client.OrderApiV3(client)
    portfolio_api = upstox_client.PortfolioApi(client)

    original = _get_original_order(order_api, order_id)
    instrument_token = unquote(str(original["instrument_token"])).strip()
    product = str(original["product"]).upper()
    original_side = str(original.get("transaction_type") or "").upper()
    if original_side not in {"BUY", "SELL"}:
        raise PartialExitError("Original order has an unsupported transaction_type.")

    try:
        lot_size = resolve_lot_size(instrument_token, strict=True)
    except Exception as exc:
        raise PartialExitError(
            f"Could not resolve the authoritative lot size for {instrument_token}: {exc}"
        ) from exc

    original_filled = int(original.get("filled_quantity") or 0)
    if original_filled % lot_size:
        raise PartialExitError(
            f"Original filled quantity ({original_filled}) is not a whole multiple of lot size ({lot_size})."
        )
    exit_quantity = request.lots_to_exit * lot_size
    if exit_quantity <= 0:
        raise PartialExitError("Calculated exit quantity must be greater than zero.")

    lock_id = f"{instrument_token}::{product}"
    audit = get_mongo_db()[_AUDIT_COLLECTION]
    locks = get_mongo_db()[_LOCK_COLLECTION]
    partial_exit_id = str(uuid.uuid4())
    lock_acquired = False
    broker_request_sent = False
    log_record = {
        "_id": partial_exit_id,
        "record_type": "PARTIAL_EXIT",
        "status": "VALIDATING",
        "original_order_id": order_id,
        "instrument_token": instrument_token,
        "trading_symbol": original.get("trading_symbol") or original.get("tradingsymbol"),
        "product": product,
        "original_transaction_type": original_side,
        "original_filled_quantity": original_filled,
        "requested_lots": request.lots_to_exit,
        "lot_size": lot_size,
        "requested_quantity": exit_quantity,
        "created_time": _now(),
        "last_modified_time": _now(),
    }

    with _LOCAL_LOCK:
        try:
            locks.insert_one({
                "_id": lock_id,
                "partial_exit_id": partial_exit_id,
                "original_order_id": order_id,
                "status": "IN_PROGRESS",
                "created_time": _now(),
            })
            lock_acquired = True
        except DuplicateKeyError as exc:
            # A previous request may have returned while the broker order was
            # still pending. Reconcile it before deciding the lock is occupied.
            if _reconcile_existing_lock(locks, audit, lock_id, order_api, portfolio_api):
                try:
                    locks.insert_one({
                        "_id": lock_id,
                        "partial_exit_id": partial_exit_id,
                        "original_order_id": order_id,
                        "status": "IN_PROGRESS",
                        "created_time": _now(),
                    })
                    lock_acquired = True
                except DuplicateKeyError:
                    raise PartialExitError(
                        "A partial exit is already in progress for this instrument and product. "
                        "Check its execution record and current broker position before retrying.",
                        status_code=409,
                    ) from exc
            else:
                raise PartialExitError(
                    "A partial exit is already in progress or has an unconfirmed broker outcome "
                    "for this instrument and product. Check its execution record and broker order book "
                    "before retrying.",
                    status_code=409,
                ) from exc

    try:
        # The audit record must exist in MongoDB before any broker mutation.
        audit.insert_one(log_record)

        positions = _get_positions(portfolio_api)
        position = _find_position(positions, instrument_token, product)
        net_quantity = int(position.get("quantity") or 0)
        if net_quantity == 0:
            raise PartialExitError("The current Upstox position is already flat.")
        expected_sign = 1 if original_side == "BUY" else -1
        if (net_quantity > 0) != (expected_sign > 0):
            raise PartialExitError(
                "The current net position direction no longer matches the original order side. "
                "No partial exit was placed."
            )

        previous_filled = _prior_filled_exits(audit, order_id)
        remaining_from_original = max(0, original_filled - previous_filled)
        available_position = abs(net_quantity)
        if exit_quantity > remaining_from_original:
            raise PartialExitError(
                f"Requested exit quantity {exit_quantity} exceeds the original order's "
                f"unexited filled quantity {remaining_from_original}."
            )
        transaction_type = "SELL" if net_quantity > 0 else "BUY"
        if transaction_type == original_side:
            raise PartialExitError("Calculated exit side is inconsistent with the current position.")
        pending_exit_quantity = _pending_exit_quantity(
            order_api, instrument_token, product, transaction_type
        )
        available_after_pending = max(0, available_position - pending_exit_quantity)
        if exit_quantity > available_after_pending:
            raise PartialExitError(
                f"Requested exit quantity {exit_quantity} exceeds available position "
                f"{available_after_pending} after reserving {pending_exit_quantity} units in pending exit orders."
            )
        if available_position % lot_size:
            raise PartialExitError(
                f"Current net position {available_position} is not aligned to lot size {lot_size}."
            )

        audit.update_one(
            {"_id": partial_exit_id},
            {"$set": {
                "status": "READY_TO_SUBMIT",
                "current_net_quantity": net_quantity,
                "previous_filled_exit_quantity": previous_filled,
                "remaining_quantity_before_exit": net_quantity,
                "transaction_type": transaction_type,
                "last_modified_time": _now(),
            }},
        )

        body = upstox_client.PlaceOrderV3Request(
            quantity=exit_quantity,
            product=product,
            validity="DAY",
            price=0,
            instrument_token=instrument_token,
            order_type="MARKET",
            transaction_type=transaction_type,
            disclosed_quantity=0,
            trigger_price=0,
            is_amo=False,
            slice=False,
        )
        broker_request_sent = True
        try:
            broker_response = _plain(order_v3.place_order(body))
        except Exception as exc:
            # The request may have reached Upstox even if the client timed out.
            audit.update_one(
                {"_id": partial_exit_id},
                {"$set": {
                    "status": "SUBMISSION_OUTCOME_UNKNOWN",
                    "error": str(exc),
                    "broker_request_sent": True,
                    "last_modified_time": _now(),
                }},
            )
            logger.exception("Partial exit placement outcome unknown for original order %s", order_id)
            raise PartialExitError(
                "Upstox placement outcome is unknown. The instrument lock was retained; "
                "check the broker order book and this execution record before retrying.",
                status_code=502,
            ) from exc

        data = _data(broker_response)
        order_ids = data.get("order_ids") or ([data["order_id"]] if data.get("order_id") else [])
        order_ids = [str(value) for value in order_ids if value]
        if not order_ids:
            audit.update_one(
                {"_id": partial_exit_id},
                {"$set": {
                    "status": "SUBMISSION_OUTCOME_UNKNOWN",
                    "broker_response": broker_response,
                    "broker_request_sent": True,
                    "last_modified_time": _now(),
                }},
            )
            raise PartialExitError(
                "Upstox returned no exit order ID. The instrument lock was retained; "
                "reconcile the broker order book before retrying.",
                status_code=502,
            )

        exit_order_id = order_ids[0]
        audit.update_one(
            {"_id": partial_exit_id},
            {"$set": {
                "status": "SUBMITTED",
                "exit_order_id": exit_order_id,
                "exit_order_ids": order_ids,
                "broker_response": broker_response,
                "broker_request_sent": True,
                "last_modified_time": _now(),
            }},
        )

        try:
            details = _data(order_api.get_order_status(order_id=exit_order_id))
            broker_status = str(details.get("status") or "").lower()
            filled_quantity = int(details.get("filled_quantity") or 0)
            pending_quantity = int(details.get("pending_quantity") or 0)
            terminal = broker_status in _TERMINAL
            local_status = (
                "COMPLETED" if broker_status == "complete" and filled_quantity == exit_quantity
                else "PARTIALLY_FILLED" if filled_quantity > 0
                else "REJECTED" if broker_status in {"rejected", "failed"}
                else broker_status.upper() or "PENDING"
            )
            update = {
                "status": local_status,
                "broker_status": broker_status or None,
                "filled_quantity": filled_quantity,
                "pending_quantity": pending_quantity,
                "average_price": details.get("average_price"),
                "status_message": details.get("status_message"),
                "order_details": details,
                "last_modified_time": _now(),
            }
            if terminal:
                fresh_positions = _get_positions(portfolio_api)
                try:
                    fresh_position = _find_position(fresh_positions, instrument_token, product)
                    update["remaining_quantity"] = int(fresh_position.get("quantity") or 0)
                except PartialExitError:
                    update["remaining_quantity"] = 0
                locks.delete_one({"_id": lock_id, "partial_exit_id": partial_exit_id})
                lock_acquired = False
            else:
                update["lock_retained"] = True
            audit.update_one({"_id": partial_exit_id}, {"$set": update})
            return {
                "status": local_status,
                "partial_exit_id": partial_exit_id,
                "original_order_id": order_id,
                "exit_order_id": exit_order_id,
                "instrument_token": instrument_token,
                "trading_symbol": log_record["trading_symbol"],
                "product": product,
                "lots_to_exit": request.lots_to_exit,
                "lot_size": lot_size,
                "requested_quantity": exit_quantity,
                "transaction_type": transaction_type,
                "filled_quantity": filled_quantity,
                "pending_quantity": pending_quantity,
                "remaining_quantity": update.get("remaining_quantity"),
                "order_details": details,
                "lock_retained": not terminal,
            }
        except PartialExitError:
            raise
        except Exception as exc:
            audit.update_one(
                {"_id": partial_exit_id},
                {"$set": {
                    "status": "DETAILS_FETCH_FAILED",
                    "exit_order_id": exit_order_id,
                    "error": str(exc),
                    "lock_retained": True,
                    "last_modified_time": _now(),
                }},
            )
            logger.exception("Could not verify partial exit order %s", exit_order_id)
            raise PartialExitError(
                f"Exit order {exit_order_id} was submitted, but its status could not be verified. "
                "The instrument lock was retained; do not retry until broker reconciliation.",
                status_code=502,
            ) from exc
    except PartialExitError as exc:
        # Validation failures before submission are safe to unlock. Unknown broker
        # outcomes explicitly retain the lock and set broker_request_sent=True.
        if not broker_request_sent:
            audit.update_one(
                {"_id": partial_exit_id},
                {"$set": {"status": "PRE_SUBMISSION_FAILED", "error": str(exc), "last_modified_time": _now()}},
            )
            if lock_acquired:
                locks.delete_one({"_id": lock_id, "partial_exit_id": partial_exit_id})
                lock_acquired = False
        raise
    except Exception as exc:
        if lock_acquired and not broker_request_sent:
            locks.delete_one({"_id": lock_id, "partial_exit_id": partial_exit_id})
            lock_acquired = False
        logger.exception("Partial exit service failed for original order %s", order_id)
        raise PartialExitError(
            "Partial exit could not be completed safely. Check the execution audit before retrying.",
            status_code=502,
        ) from exc
