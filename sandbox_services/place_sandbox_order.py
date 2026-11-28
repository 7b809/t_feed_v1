from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

from core.config import ISOLATED_DATA_DIR, SANDBOX_API_KEY, SANDBOX_BASE_URL
from core.logger import get_logger

logger = get_logger(__file__)
IST = ZoneInfo("Asia/Kolkata")

ORDER_SANDBOX_URL = f"{SANDBOX_BASE_URL.rstrip('/')}/api/external/v1/orders/place-service"
ORDERS_FILENAME = "sandbox_orders.json"
MASKED_TOKEN = "xxxxxx"
_FILE_LOCK = threading.Lock()


def _now_ist() -> datetime:
    """Return current timezone-aware datetime in IST."""
    return datetime.now(IST)


def _format_ist_12hr_sanitized(dt: datetime) -> str:
    """Format IST datetime as a sanitized 12-hour string (e.g., '02-53-00-AM')."""
    raw_12hr = dt.astimezone(IST).strftime("%I:%M:%S %p")
    return re.sub(r"[^A-Za-z0-9-]+", "-", raw_12hr).strip("-")


def _build_request_payload(order_payload: dict[str, Any], api_token: str) -> dict[str, Any]:
    """Return a copy of order_payload with api_token included in the body."""
    payload = copy.deepcopy(order_payload)
    if not payload.get("api_token"):
        payload["api_token"] = api_token
    return payload


def _sanitize_payload_for_storage(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of payload with sensitive api_token masked as 'xxxxxx'."""
    sanitized = copy.deepcopy(payload)
    if isinstance(sanitized, dict) and "api_token" in sanitized:
        sanitized["api_token"] = MASKED_TOKEN
    return sanitized


def _get_orders_file_path() -> Path:
    """Resolve and ensure the isolated orders file path inside ISOLATED_DATA_DIR."""
    isolated_dir = Path(ISOLATED_DATA_DIR)
    isolated_dir.mkdir(parents=True, exist_ok=True)
    return isolated_dir / ORDERS_FILENAME


def _load_orders_store(file_path: Path, today_str: str) -> dict[str, Any]:
    """Load existing orders store or initialize a fresh structure for today."""
    default_store: dict[str, Any] = {
        "date": today_str,
        "orders_data": [],
    }

    if not file_path.exists():
        return default_store

    try:
        content = file_path.read_text(encoding="utf-8").strip()
        if not content:
            return default_store

        data = json.loads(content)
        if not isinstance(data, dict):
            logger.warning(f"Unexpected JSON root in {file_path}; resetting structure.")
            return default_store

        orders_list = data.get("orders_data")
        if not isinstance(orders_list, list):
            orders_list = []

        return {
            "date": today_str,
            "orders_data": orders_list,
        }
    except json.JSONDecodeError as e:
        logger.error(f"Corrupted JSON in {file_path}; starting fresh list: {e}")
        return default_store
    except OSError as e:
        logger.error(f"Failed reading orders file {file_path}: {e}")
        return default_store


def _append_order_record(
    request_payload: dict[str, Any],
    response_json: Any,
    recorded_at: datetime,
) -> bool:
    """Atomically append a sanitized order record to sandbox_orders.json."""
    record = {
        "datetime": _format_ist_12hr_sanitized(recorded_at),
        "request_payload": _sanitize_payload_for_storage(request_payload),
        "response": response_json,
    }
    today_str = recorded_at.astimezone(IST).strftime("%Y-%m-%d")

    with _FILE_LOCK:
        try:
            file_path = _get_orders_file_path()
            store = _load_orders_store(file_path, today_str)
            store["date"] = today_str
            store["orders_data"].append(record)

            fd, tmp_path = tempfile.mkstemp(
                prefix=".sandbox_orders_",
                suffix=".tmp",
                dir=str(file_path.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                    json.dump(store, tmp_file, indent=2, ensure_ascii=False)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                os.replace(tmp_path, file_path)
            except Exception:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
                raise

            logger.info(f"Saved sanitized order record to {file_path}")
            return True
        except OSError as e:
            logger.error(f"Disk/file error while saving sandbox order: {e}")
            return False
        except Exception as e:
            logger.exception(f"Unexpected error while saving sandbox order: {e}")
            return False


def place_sandbox_order(
    order_payload: dict[str, Any],
    callback: Callable[[dict[str, Any]], None] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any] | None:
    """
    Place an order in the sandbox environment using api_token in the payload,
    log the result, and append a sanitized record to sandbox_orders.json.
    """
    if not isinstance(order_payload, dict) or not order_payload:
        logger.error("Invalid or empty order_payload provided; order not placed.")
        return None

    effective_token = order_payload.get("api_token") or SANDBOX_API_KEY
    if not effective_token:
        logger.error("SANDBOX_API_KEY and payload api_token are both missing; order not placed.")
        return None

    request_payload = _build_request_payload(order_payload, str(effective_token))
    headers = {
        "Content-Type": "application/json",
    }

    order_time = _now_ist()
    logger.info(f"Placing sandbox order at {_format_ist_12hr_sanitized(order_time)}")

    try:
        response = requests.post(
            ORDER_SANDBOX_URL,
            headers=headers,
            json=request_payload,
            timeout=timeout,
        )
        response.raise_for_status()

        try:
            response_data = response.json()
        except ValueError as e:
            logger.error(f"Order HTTP request succeeded, but response was invalid JSON: {e}")
            return None

        logger.info("Order placed successfully")
        _append_order_record(
            request_payload=request_payload,
            response_json=response_data,
            recorded_at=order_time,
        )

        if callback is not None:
            try:
                callback(response_data)
            except Exception as cb_err:
                logger.exception(f"Order placed, but callback raised an error: {cb_err}")

        return response_data

    except requests.exceptions.Timeout as e:
        logger.error(f"Order request timed out after {timeout}s: {e}")
    except requests.exceptions.ConnectionError as e:
        logger.error(f"Network connection error while placing order: {e}")
    except requests.exceptions.HTTPError as e:
        status_code = e.response.status_code if e.response is not None else "unknown"
        body_text = e.response.text if e.response is not None else ""
        logger.error(f"HTTP error placing order (status={status_code}): {e} | body={body_text}")
    except requests.exceptions.RequestException as e:
        logger.error(f"Failed to place order due to request error: {e}")
    except Exception as e:
        logger.exception(f"Unexpected error while placing order: {e}")

    return None