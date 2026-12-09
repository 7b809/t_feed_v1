"""Sandbox order placement and tick-driven proxy exit management."""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from sandbox_services.sandbox_response_adapter import SchemaValidationError, normalize_place_by_budget_response

from core.config import (
    SANDBOX_BASE_URL, SANDBOX_API_KEY, SANDBOX_ORDERS_ENABLED,
    SANDBOX_UNDERLYING_KEY, SANDBOX_BUDGET_MIN, SANDBOX_BUDGET_MAX,
    SANDBOX_LOT, SANDBOX_HTTP_TIMEOUT_SECONDS,
)
from core.logger import get_logger
from services.isolation_telegram_service import send_private_isolation_html

logger = get_logger(__file__)
IST = ZoneInfo("Asia/Kolkata")
_ORDER_LOCK = threading.RLock()


def _now():
    return datetime.now(IST).isoformat()


def _safe(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "unknown")).strip("._") or "unknown"


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _atomic_write(path: Path, document: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix="sandbox_order_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2, ensure_ascii=False, allow_nan=False, default=str)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _load_json(path: Path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _claim_once(path: Path, suffix: str) -> bool:
    """Cross-process one-shot claim using O_EXCL; claim files are intentionally retained."""
    claim_path = path.with_suffix(path.suffix + suffix)
    claim_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(str(claim_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    try:
        os.write(descriptor, _now().encode("utf-8"))
    finally:
        os.close(descriptor)
    return True


def _response_body(response):
    try:
        value = response.json()
        return value if isinstance(value, dict) else {"response_json": value}
    except (ValueError, TypeError, AttributeError):
        return {"response_text": str(getattr(response, "text", "") or "")[:5000]}




def _sandbox_audit_path(internal_order_id):
    """Return the local JSON audit path for one internal sandbox order."""
    root = Path(os.getenv("SANDBOX_ORDERS_AUDIT_DIR", "data/sandbox_orders"))
    return root / f"{_safe(internal_order_id)}.json"


def _redact_audit_value(value):
    """Recursively redact credentials while retaining all operational payload fields."""
    sensitive_keys = {
        "api_token", "access_token", "auth_token", "token",
        "api_key", "authorization", "password", "passwd", "secret",
    }
    if isinstance(value, dict):
        return {
            key: ("[REDACTED]" if str(key).strip().lower() in sensitive_keys
                  else _redact_audit_value(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_audit_value(item) for item in value]
    if isinstance(value, str):
        return re.sub(
            r"(?i)([?&](?:api_token|access_token|auth_token|token|api_key|password|secret)=)[^&\s]+",
            r"\1[REDACTED]",
            value,
        )
    return value


def _audit_request_start(internal_order_id, request_type, url, payload, metadata=None):
    """Persist the full non-secret request details before making the HTTP call."""
    path = _sandbox_audit_path(internal_order_id)
    document = _load_json(path) or {
        "internal_order_id": str(internal_order_id),
        "created_at_ist": _now(),
        "requests": [],
    }
    requests_log = document.setdefault("requests", [])
    request_id = f"{_safe(request_type)}-{len(requests_log) + 1:03d}"
    requests_log.append({
        "request_id": request_id,
        "request_type": request_type,
        "request_started_at_ist": _now(),
        "request_url": _redact_audit_value(str(url)),
        "request_payload": _redact_audit_value(payload),
        "metadata": _redact_audit_value(metadata or {}),
        "http_status": None,
        "response_payload": None,
        "request_state": "pending",
    })
    document["updated_at_ist"] = _now()
    _atomic_write(path, document)
    return request_id


def _audit_request_finish(internal_order_id, request_id, http_status=None,
                          response_payload=None, error=None, normalized_response=None):
    """Attach the HTTP response (or transport error) to its archived request."""
    path = _sandbox_audit_path(internal_order_id)
    document = _load_json(path) or {
        "internal_order_id": str(internal_order_id),
        "created_at_ist": _now(),
        "requests": [],
    }
    for item in reversed(document.setdefault("requests", [])):
        if item.get("request_id") == request_id:
            item.update({
                "response_received_at_ist": _now(),
                "http_status": http_status,
                "response_payload": _redact_audit_value(response_payload),
                "request_state": "response_received" if error is None else "transport_error",
            })
            if error is not None:
                item["transport_error"] = str(error)[:1000]
            if normalized_response is not None:
                item["normalized_response"] = _redact_audit_value(normalized_response)
            break
    document["updated_at_ist"] = _now()
    _atomic_write(path, document)


def _notify_placement(document, execution):
    signal = document.get("first_signal") or {}
    target = document.get("target") or {}
    calc = document.get("calculation") or {}
    body = execution.get("normalized_response") or {}
    details = body.get("order_details") or []
    detail = details[0] if details and isinstance(details[0], dict) else {}
    lines = [
        "🧾 <b>SANDBOX ORDER PLACEMENT</b>",
        f"<b>Placement state:</b> {html.escape(str(execution.get('placement_state') or 'unknown'))}",
        f"<b>Order ID:</b> <code>{html.escape(str(execution.get('order_id') or '—'))}</code>",
        f"<b>Placement status:</b> {html.escape(str(execution.get('placement_status') or '—'))}",
        f"<b>API status:</b> {html.escape(str(execution.get('api_status') or '—'))}",
        f"<b>HTTP status:</b> {html.escape(str(execution.get('http_status') or '—'))}",
        "",
        "<b>Signal details</b>",
        f"<b>Interval / direction:</b> {html.escape(str(document.get('interval') or '—'))} / {html.escape(str(signal.get('signal') or '—').upper())}",
        f"<b>Signal time:</b> <code>{html.escape(str(signal.get('confirmed_time') or '—'))}</code>",
        f"<b>Signal instrument:</b> <code>{html.escape(str((document.get('signal_source') or {}).get('instrument_key') or '—'))}</code>",
        f"<b>Option type:</b> {html.escape(str(execution.get('option_type') or '—'))}",
        f"<b>Signal entry reference:</b> {calc.get('entry_price', target.get('entry_price', '—'))}",
        f"<b>Proxy Stop-Loss:</b> {calc.get('stop_loss', '—')}",
        f"<b>Proxy Target:</b> {calc.get('target_price', '—')}",
        "",
        "<b>Sandbox request</b>",
        f"<b>Tag:</b> <code>{html.escape(str(execution.get('tag') or '—'))}</code>",
        f"<b>Underlying:</b> <code>{html.escape(str(execution.get('underlying_key') or '—'))}</code>",
        f"<b>Budget:</b> {execution.get('budget_min', '—')} – {execution.get('budget_max', '—')}",
        f"<b>Lots:</b> {execution.get('lot', '—')}",
        f"<b>Execute enabled:</b> {execution.get('execute', False)}",
        "",
        "<b>Sandbox-selected contract</b>",
        f"<b>Trading symbol:</b> {html.escape(str(execution.get('trading_symbol') or detail.get('trading_symbol') or '—'))}",
        f"<b>Instrument token:</b> <code>{html.escape(str(execution.get('instrument_token') or detail.get('instrument_token') or '—'))}</code>",
        f"<b>Quantity:</b> {html.escape(str(execution.get('quantity') or detail.get('quantity') or '—'))}",
        f"<b>Average price:</b> {html.escape(str(execution.get('average_price') or detail.get('average_price') or '—'))}",
        f"<b>Sandbox flag:</b> {html.escape(str(execution.get('sandbox', '—')))}",
        "",
        f"<b>Error / note:</b> {html.escape(str(execution.get('error') or '—'))}",
        "<i>SL/Target triggers use the isolated signal instrument; the purchased sandbox position is exited by its actual order ID.</i>",
    ]
    try:
        return send_private_isolation_html("\n".join(lines))
    except Exception:
        logger.exception("Private sandbox placement Telegram notification failed | tag=%s", execution.get("tag"))
        return False


class SandboxOrderExecutionService:
    def __init__(self, root=None):
        self.root = Path(root or os.getenv("ISOLATED_DATA_DIR", "data/isolated"))

    @staticmethod
    def _internal_order_id(document):
        """Stable full-length application/audit identifier for one signal event."""
        signal = document.get("first_signal") or {}
        source = document.get("signal_source") or {}
        raw = "|".join((
            str(document.get("isolation_id") or ""),
            str(document.get("trade_date_ist") or ""),
            str(signal.get("confirmed_time") or ""),
            str(source.get("instrument_key") or ""),
            str(document.get("interval") or ""),
        ))
        return "st-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    @staticmethod
    def _tag(document):
        """Build a readable, deterministic broker tag within the 20-char API limit."""
        signal = document.get("first_signal") or {}
        target = document.get("target") or {}
        direction = str(signal.get("signal") or "").strip().lower()
        if direction not in {"buy", "sell"}:
            direction = "unknown"

        strike = str(
            target.get("strike")
            or target.get("strike_price")
            or target.get("strike_value")
            or ""
        ).strip()
        if not strike:
            symbol = str(target.get("trading_symbol") or "").strip().upper()
            # Standard NSE option symbols encode expiry before the strike,
            # e.g. NIFTY26D0827800CE. Anchor after the expiry token so the
            # final expiry digit is not accidentally included in the strike.
            match = re.search(r"\d{2}[A-Z]\d{2}(\d{4,6})(?:CE|PE)$", symbol)
            if not match:
                # Fallback for symbols without the standard YY<month>D<DD>
                # expiry segment: use the final five digits before CE/PE.
                match = re.search(r"(\d{5})(?:CE|PE)$", symbol)
            strike = match.group(1) if match else "na"
        strike = re.sub(r"\D", "", strike) or "na"

        # Use the first signal's confirmed IST time as the readable suffix.
        # Example: st_buy_27800_1m_0924. This keeps the broker tag meaningful
        # and within the API's 20-character limit for standard 5-digit strikes.
        confirmed_time = str(signal.get("confirmed_time") or "").strip()
        tag_time = "0000"
        if confirmed_time:
            try:
                parsed_time = datetime.fromisoformat(confirmed_time.replace("Z", "+00:00"))
                if parsed_time.tzinfo is not None:
                    parsed_time = parsed_time.astimezone(IST)
                tag_time = parsed_time.strftime("%H%M")
            except ValueError:
                time_match = re.search(r"(?<!\\d)([01]\\d|2[0-3]):?([0-5]\\d)(?!\\d)", confirmed_time)
                if time_match:
                    tag_time = "".join(time_match.groups())

        # Broker tags are limited to 20 characters. Compact direction
        # codes preserve the complete strike and HHMM timestamp for both sides.
        direction_code = {"buy": "b", "sell": "s"}.get(direction, "u")
        return f"st_{direction_code}_{strike}_1m_{tag_time}"[:20]

    @staticmethod
    def _option_type(document):
        target = document.get("target") or {}
        value = str(target.get("option_type") or "").strip().upper()
        if value in {"CE", "PE"}:
            return value
        match = re.search(r"(CE|PE)$", str(target.get("trading_symbol") or "").strip().upper())
        return match.group(1) if match else None

    def place_for_plan(self, document, output_path):
        path = Path(output_path)
        with _ORDER_LOCK:
            execution = document.setdefault("execution", {})
            signal = document.get("first_signal") or {}
            interval = str(document.get("interval") or "").strip().lower()
            signal_direction = str(signal.get("signal") or "").strip().lower()
            if interval != "1m" or signal_direction not in {"buy", "sell"}:
                execution.update({
                    "mode": "sandbox_only",
                    "order_placed": False,
                    "placement_state": "not_eligible",
                    "error": "Automatic sandbox orders are restricted to the first eligible 1m BUY or SELL signal.",
                })
                _atomic_write(path, document)
                logger.info("Sandbox placement skipped for non-eligible signal | interval=%s | signal=%s",
                            interval, signal.get("signal"))
                return execution
            if execution.get("placement_attempted"):
                logger.warning("Sandbox placement skipped: attempt already persisted | tag=%s", execution.get("tag"))
                return execution

            option_type = self._option_type(document)
            internal_order_id = self._internal_order_id(document)
            tag = self._tag(document)
            if option_type not in {"CE", "PE"}:
                execution.update({
                    "mode": "sandbox_only", "order_placed": False,
                    "placement_state": "invalid_option_type",
                    "error": "Cannot derive mandatory CE/PE option_type from selected signal instrument.",
                    "tag": tag,
                })
                _atomic_write(path, document)
                logger.error("Sandbox placement blocked: missing CE/PE | tag=%s", tag)
                _notify_placement(document, execution)
                return execution

            try:
                budget_min, budget_max, lot = float(SANDBOX_BUDGET_MIN), float(SANDBOX_BUDGET_MAX), int(SANDBOX_LOT)
                if budget_min <= 0 or budget_max < budget_min or lot < 1:
                    raise ValueError("Sandbox budget/lot configuration is invalid.")
            except (TypeError, ValueError) as exc:
                execution.update({
                    "mode": "sandbox_only", "order_placed": False,
                    "placement_state": "invalid_configuration", "error": str(exc),
                    "tag": tag, "option_type": option_type,
                })
                _atomic_write(path, document)
                logger.exception("Sandbox placement blocked by invalid config | tag=%s", tag)
                _notify_placement(document, execution)
                return execution

            if not _claim_once(path, ".place.lock"):
                execution.update({
                    "placement_state": execution.get("placement_state") or "placement_claim_exists",
                    "placement_attempted": True,
                })
                logger.warning("Sandbox placement suppressed by existing cross-process claim | tag=%s", tag)
                return execution

            payload = {
                "api_token": SANDBOX_API_KEY,
                "underlying_key": SANDBOX_UNDERLYING_KEY or "NSE_INDEX|Nifty 50",
                "tag": tag, "budget_min": budget_min, "budget_max": budget_max,
                "option_type": option_type, "lot": lot,
                "execute": bool(SANDBOX_ORDERS_ENABLED),
            }
            execution.update({
                "mode": "sandbox_only", "order_placed": False,
                "placement_attempted": True, "placement_state": "request_in_progress",
                "internal_order_id": internal_order_id,
                "tag": tag, "option_type": option_type,
                "underlying_key": payload["underlying_key"],
                "budget_min": budget_min, "budget_max": budget_max, "lot": lot,
                "execute": payload["execute"],
                "request_url": f"{SANDBOX_BASE_URL}/api/external/v1/options/place-by-budget" if SANDBOX_BASE_URL else None,
                "request_payload_redacted": {k: v for k, v in payload.items() if k != "api_token"},
                "request_started_at_ist": _now(),
            })
            # Persist before POST so a crash/restart cannot blindly place twice.
            _atomic_write(path, document)
            if not SANDBOX_BASE_URL or not SANDBOX_API_KEY:
                execution.update({
                    "placement_state": "configuration_error",
                    "error": "SANDBOX_BASE_URL or SANDBOX_API_KEY is not configured.",
                    "response_received_at_ist": _now(),
                })
                _atomic_write(path, document)
                logger.error("Sandbox placement blocked: missing URL/API key | tag=%s", tag)
                _notify_placement(document, execution)
                return execution

            url = f"{SANDBOX_BASE_URL}/api/external/v1/options/place-by-budget"
            logger.info(
                "Sandbox placement POST | tag=%s | option_type=%s | budget=%s-%s | lot=%s | execute=%s",
                tag, option_type, budget_min, budget_max, lot, payload["execute"],
            )
            audit_request_id = _audit_request_start(
                internal_order_id, "placement", url, payload,
                metadata={
                    "isolation_id": document.get("isolation_id"),
                    "interval": interval,
                    "option_type": option_type,
                },
            )
            try:
                response = requests.post(url, json=payload, timeout=SANDBOX_HTTP_TIMEOUT_SECONDS)
                body = _response_body(response)
                status_code = getattr(response, "status_code", None)
                _audit_request_finish(internal_order_id, audit_request_id, status_code, body)
                if int(status_code or 0) == 422:
                    from sandbox_services.sandbox_response_adapter import validate_error_response
                    try:
                        validate_error_response(body)
                    except SchemaValidationError as exc:
                        execution.update({
                            "http_status": status_code, "response": body,
                            "response_received_at_ist": _now(), "order_placed": False,
                            "position_open": False, "placement_state": "SCHEMA_VALIDATION_FAILED",
                            "schema_validation_errors": exc.errors,
                            "error": "HTTP 422 response did not match the active error schema.",
                        })
                        _audit_request_finish(internal_order_id, audit_request_id, status_code, body,
                            normalized_response={"schema_validation_errors": exc.errors})
                        _atomic_write(path, document)
                        _notify_placement(document, execution)
                        return execution
                    validation_details = body.get("detail", body)
                    execution.update({
                        "http_status": status_code, "response": body,
                        "response_received_at_ist": _now(), "order_placed": False,
                        "position_open": False, "placement_state": "VALIDATION_REJECTED",
                        "validation_error": validation_details,
                        "error": "Sandbox API rejected the placement payload with HTTP 422; automatic retry is suppressed.",
                    })
                    _audit_request_finish(internal_order_id, audit_request_id, status_code, body,
                        normalized_response={"schema_version": "error-1.0.0", "validation_error": validation_details})
                    _atomic_write(path, document)
                    logger.error(
                        "Sandbox placement validation rejected; retry suppressed | tag=%s | internal_order_id=%s | details=%s",
                        tag, internal_order_id, validation_details,
                    )
                    _notify_placement(document, execution)
                    return execution

                try:
                    normalized = normalize_place_by_budget_response(body)
                except SchemaValidationError as exc:
                    execution.update({
                        "http_status": status_code, "response": body,
                        "response_received_at_ist": _now(), "order_placed": False,
                        "position_open": False, "filled_quantity": 0,
                        "placement_state": "SCHEMA_VALIDATION_FAILED",
                        "schema_validation_errors": exc.errors,
                        "response_schema_version": exc.schema_version,
                        "error": "Sandbox response did not match the active response schema; position management is disabled.",
                    })
                    _audit_request_finish(internal_order_id, audit_request_id, status_code, body,
                        normalized_response={"schema_validation_errors": exc.errors,
                                             "schema_version": exc.schema_version})
                    _atomic_write(path, document)
                    logger.error("Sandbox response schema validation failed | tag=%s | errors=%s", tag, exc.errors)
                    _notify_placement(document, execution)
                    return execution

                _audit_request_finish(internal_order_id, audit_request_id, status_code, body,
                                      normalized_response=normalized)
                order_id = normalized["order_id"]
                placement_accepted = (
                    200 <= int(status_code or 0) < 300
                    and normalized["api_status"] == "SUCCESS"
                    and normalized["mode"] == "EXECUTE"
                    and normalized["placement_result_status"] == "SUCCESS"
                    and normalized["placement_status"] == "ACCEPTED"
                    and bool(order_id)
                )
                position_open = (
                    placement_accepted and payload["execute"] is True
                    and normalized["position_open"] is True
                    and normalized["filled_quantity"] > 0
                )
                detail = normalized["order_details"][0]
                execution.update({
                    "http_status": status_code, "response": body,
                    "normalized_response": normalized,
                    "response_schema_version": normalized["schema_version"],
                    "response_received_at_ist": _now(), "order_id": order_id,
                    "order_ids": normalized["order_ids"],
                    "api_status": normalized["api_status"], "mode": normalized["mode"],
                    "placement_result_status": normalized["placement_result_status"],
                    "placement_status": normalized["placement_status"],
                    "execution_status": normalized["execution_status"],
                    "successful_orders": normalized["successful_orders"],
                    "failed_orders": normalized["failed_orders"],
                    "filled_quantity": normalized["filled_quantity"],
                    "average_price": normalized["average_price"],
                    "rejection_reason": normalized["rejection_reason"],
                    "placement_accepted": placement_accepted,
                    "position_open": position_open, "order_placed": position_open,
                    "placement_state": (
                        "preview_only" if not payload["execute"] else
                        "execution_rejected" if normalized["execution_status"] in {"REJECTED", "CANCELLED"} and not position_open else
                        "partially_filled" if position_open and normalized["execution_status"] in {"PARTIALLY_FILLED", "PARTIAL"} else
                        "filled" if position_open else
                        "accepted_unfilled" if placement_accepted else
                        "placement_rejected_or_unconfirmed"
                    ),
                })
                for field in ("instrument_token", "trading_symbol", "quantity"):
                    execution[field] = execution.get(field) or detail.get(field)
                if not placement_accepted:
                    execution["error"] = "Sandbox API or placement result did not confirm an accepted placement."
                elif payload["execute"] and not position_open:
                    execution["error"] = normalized["rejection_reason"] or (
                        "Placement accepted, but no filled position was confirmed; exit monitoring remains disabled."
                    )
                _atomic_write(path, document)
                logger.info(
                    "Sandbox placement normalized | tag=%s | placement=%s | execution=%s | filled=%s | position_open=%s",
                    tag, normalized["placement_status"], normalized["execution_status"],
                    normalized["filled_quantity"], position_open,
                )
                _notify_placement(document, execution)
            except requests.RequestException as exc:
                _audit_request_finish(internal_order_id, audit_request_id, error=f"{type(exc).__name__}: {str(exc)[:500]}")
                execution.update({
                    "placement_state": "outcome_unknown",
                    "error": f"{type(exc).__name__}: {str(exc)[:500]}",
                    "response_received_at_ist": _now(),
                })
                _atomic_write(path, document)
                logger.exception("Sandbox placement outcome unknown; retry suppressed | tag=%s", tag)
                _notify_placement(document, execution)
            except Exception as exc:
                _audit_request_finish(internal_order_id, audit_request_id, error=f"{type(exc).__name__}: {str(exc)[:500]}")
                execution.update({
                    "placement_state": "internal_error",
                    "error": f"{type(exc).__name__}: {str(exc)[:500]}",
                    "response_received_at_ist": _now(),
                })
                _atomic_write(path, document)
                logger.exception("Sandbox placement processing failed | tag=%s", tag)
                _notify_placement(document, execution)
            return execution


def _plan_path(record):
    root = Path(os.getenv("ISOLATED_DATA_DIR", "data/isolated"))
    date = str(record.get("trade_date_ist") or datetime.now(IST).date().isoformat())
    isolation_id = str(record.get("isolation_id") or f"{date}__{record.get('instrument_key') or 'unknown'}")
    return root / "sandbox_services" / date.replace("-", "") / f"{_safe(isolation_id)}_1m.json"


def _notify_exit(document, execution, result_text):
    signal = document.get("first_signal") or {}
    message = "\n".join([
        "🚨 <b>SANDBOX EXIT TRIGGERED</b>",
        f"<b>Exit reason:</b> {html.escape(str(execution.get('exit_reason') or '—'))}",
        f"<b>Order ID:</b> <code>{html.escape(str(execution.get('order_id') or '—'))}</code>",
        f"<b>Signal:</b> {html.escape(str(signal.get('signal') or '—').upper())} · {html.escape(str(document.get('interval') or '—'))}",
        f"<b>Signal instrument:</b> <code>{html.escape(str((document.get('signal_source') or {}).get('instrument_key') or '—'))}</code>",
        f"<b>Sandbox contract:</b> {html.escape(str(execution.get('trading_symbol') or execution.get('instrument_token') or '—'))}",
        f"<b>Trigger LTP:</b> {execution.get('exit_trigger_ltp', '—')}",
        f"<b>Proxy Stop-Loss:</b> {(document.get('calculation') or {}).get('stop_loss', '—')}",
        f"<b>Proxy Target:</b> {(document.get('calculation') or {}).get('target_price', '—')}",
        f"<b>Exit API:</b> {html.escape(result_text)}",
        "<i>Proxy trigger uses the isolated signal instrument; the exit request uses the sandbox order ID.</i>",
    ])
    try:
        return send_private_isolation_html(message)
    except Exception:
        logger.exception("Private sandbox exit Telegram failed | order_id=%s", execution.get("order_id"))
        return False


def monitor_sandbox_order_tick(record, feed_instrument_key, quote):
    """Check a fresh signal-source tick and issue at most one exit POST."""
    path = _plan_path(record)
    with _ORDER_LOCK:
        document = _load_json(path)
        if not document:
            return {"state": "no_plan"}
        execution = document.get("execution") or {}
        if (not execution.get("position_open") or not execution.get("order_id")
                or _number(execution.get("filled_quantity")) is None
                or _number(execution.get("filled_quantity")) <= 0):
            return {"state": "no_filled_position"}
        if execution.get("exit_request_attempted"):
            return {"state": "exit_already_attempted"}
        source_key = str((document.get("signal_source") or {}).get("instrument_key") or "")
        if str(feed_instrument_key or "") != source_key:
            return {"state": "not_signal_source"}
        if isinstance(quote, dict):
            if quote.get("stale") is True:
                return {"state": "stale_quote"}
            ltp = _number(quote.get("ltp"))
            received_at = quote.get("received_at") or _now()
        else:
            ltp, received_at = _number(quote), _now()
        if ltp is None or ltp <= 0:
            return {"state": "invalid_quote"}
        calc = document.get("calculation") or {}
        stop_loss, target = _number(calc.get("stop_loss")), _number(calc.get("target_price"))
        if stop_loss is None or target is None:
            return {"state": "missing_exit_levels"}
        reason = "STOP_LOSS" if ltp <= stop_loss else ("TARGET" if ltp >= target else None)
        if reason is None:
            return {"state": "monitoring", "ltp": ltp}

        order_id = str(execution["order_id"])
        # File claim also protects against multiple application processes/workers.
        if not _claim_once(path, ".exit.lock"):
            execution["exit_request_attempted"] = True
            execution["exit_state"] = execution.get("exit_state") or "exit_claim_exists"
            _atomic_write(path, document)
            logger.warning("Sandbox exit suppressed by existing cross-process claim | order_id=%s", order_id)
            return {"state": "exit_already_attempted"}
        # Persist the exit claim before POST; all later ticks become no-ops.
        execution.update({
            "exit_request_attempted": True, "exit_state": "exit_requested",
            "exit_reason": reason, "exit_trigger_instrument_key": source_key,
            "exit_trigger_ltp": ltp, "exit_trigger_received_at_ist": received_at,
            "exit_triggered_at_ist": _now(),
            "exit_request_payload_redacted": {"order_ids": [order_id]},
        })
        document["execution"] = execution
        _atomic_write(path, document)

        if not SANDBOX_BASE_URL or not SANDBOX_API_KEY:
            execution.update({"exit_state": "exit_request_failed",
                              "exit_error": "SANDBOX_BASE_URL or SANDBOX_API_KEY is not configured."})
            _atomic_write(path, document)
            logger.error("Sandbox exit blocked: configuration missing | order_id=%s", order_id)
            _notify_exit(document, execution, "Configuration missing; request not sent.")
            return {"state": "exit_request_failed", "reason": reason}

        url = f"{SANDBOX_BASE_URL}/api/v1/orders/exit-by-ids"
        payload = {"order_ids": [order_id], "api_token": SANDBOX_API_KEY}
        internal_order_id = str(
            execution.get("internal_order_id") or execution.get("tag") or f"exit-{order_id}"
        )
        execution["internal_order_id"] = internal_order_id
        audit_request_id = _audit_request_start(
            internal_order_id, "exit", url, payload,
            metadata={
                "isolation_id": document.get("isolation_id"),
                "broker_order_id": order_id,
                "exit_reason": reason,
            },
        )
        _atomic_write(path, document)
        logger.warning("Sandbox exit triggered | order_id=%s | reason=%s | signal_key=%s | LTP=%.4f | SL=%.4f | target=%.4f",
                       order_id, reason, source_key, ltp, stop_loss, target)
        try:
            response = requests.post(url, json=payload, timeout=SANDBOX_HTTP_TIMEOUT_SECONDS)
            body = _response_body(response)
            _audit_request_finish(
                internal_order_id, audit_request_id,
                getattr(response, "status_code", None), body,
            )
            execution.update({
                "exit_state": "exit_response_recorded",
                "exit_http_status": getattr(response, "status_code", None),
                "exit_response": body, "exit_response_received_at_ist": _now(),
            })
            _atomic_write(path, document)
            logger.info("Sandbox exit response archived | order_id=%s | reason=%s | HTTP=%s",
                        order_id, reason, execution.get("exit_http_status"))
            _notify_exit(document, execution, f"Response recorded (HTTP {execution.get('exit_http_status')}).")
            return {"state": "exit_response_recorded", "reason": reason}
        except requests.RequestException as exc:
            _audit_request_finish(
                internal_order_id, audit_request_id,
                error=f"{type(exc).__name__}: {str(exc)[:500]}",
            )
            execution.update({
                "exit_state": "exit_outcome_unknown",
                "exit_error": f"{type(exc).__name__}: {str(exc)[:500]}",
                "exit_response_received_at_ist": _now(),
            })
            _atomic_write(path, document)
            logger.exception("Sandbox exit outcome unknown; duplicate retry suppressed | order_id=%s", order_id)
            _notify_exit(document, execution, "Outcome unknown; automatic retry suppressed to prevent duplicate exits.")
            return {"state": "exit_outcome_unknown", "reason": reason}
        except Exception as exc:
            _audit_request_finish(
                internal_order_id, audit_request_id,
                error=f"{type(exc).__name__}: {str(exc)[:500]}",
            )
            execution.update({
                "exit_state": "exit_outcome_unknown",
                "exit_error": f"{type(exc).__name__}: {str(exc)[:500]}",
                "exit_response_received_at_ist": _now(),
            })
            _atomic_write(path, document)
            logger.exception("Sandbox exit processing failed; duplicate retry suppressed | order_id=%s", order_id)
            _notify_exit(document, execution, "Processing failed; automatic retry suppressed to prevent duplicate exits.")
            return {"state": "exit_outcome_unknown", "reason": reason}
