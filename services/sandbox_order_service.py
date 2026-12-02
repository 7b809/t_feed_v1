"""Final-window Supertrend signal selection and sandbox order orchestration.

This service deliberately stays separate from the HTTP order implementation.
It selects the latest 1-minute signal across the isolated/opposite legs and
calls sandbox_services.place_sandbox_order without changing that module.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from core.config import ISOLATED_DATA_DIR, SANDBOX_ORDERS_ENABLED, TIMEZONE
from core.logger import get_logger
from sandbox_services.place_sandbox_order import place_sandbox_order
from services.isolation_telegram_service import notify_sandbox_order_placed

MAX_ORDER_NOTIFICATION_ATTEMPTS = 3

logger = get_logger(__file__)
IST = ZoneInfo(TIMEZONE)
_ORDER_LOCK = threading.Lock()


def _parse_signal_time(value: object) -> datetime:
    raw = str(value or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=IST)
    return parsed.astimezone(IST)


def _state_path() -> Path:
    return Path(ISOLATED_DATA_DIR) / "sandbox_order_state.json"


def _load_state(trade_date: str) -> dict:
    path = _state_path()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(state, dict) and state.get("trade_date_ist") == trade_date:
            return state
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        logger.exception("Could not read sandbox order state: %s", path)
    return {"schema_version": 1, "trade_date_ist": trade_date, "status": "not_attempted"}


def _save_state(state: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(
        prefix=".sandbox_order_state_",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, ensure_ascii=False, default=str)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


class SandboxOrderService:
    """Select and submit at most one sandbox order attempt per trading day."""

    def _deliver_order_notification(self, state: dict) -> dict:
        """Deliver/retry order notifications without ever resubmitting the order."""
        notification = state.setdefault("telegram_notification", {
            "status": "pending", "attempts": 0,
            "group_delivered": False, "private_delivered": False,
            "group_skipped": False, "private_skipped": False,
        })
        if int(notification.get("attempts", 0)) >= MAX_ORDER_NOTIFICATION_ATTEMPTS:
            return notification
        group_complete = notification.get("group_delivered") or notification.get("group_skipped")
        private_complete = notification.get("private_delivered") or notification.get("private_skipped")
        if group_complete and private_complete:
            notification["status"] = "delivered"
            return notification
        context = state.get("notification_context")
        if not isinstance(context, dict):
            logger.error("Sandbox order notification context missing | signal_id=%s", state.get("signal_id"))
            notification["status"] = "failed"
            return notification
        notification["attempts"] = int(notification.get("attempts", 0)) + 1
        notification["last_attempt_at_ist"] = datetime.now(IST).isoformat()
        try:
            outcomes = notify_sandbox_order_placed(
                context,
                send_group=not bool(group_complete),
                send_private=not bool(private_complete),
            )
        except Exception as exc:
            logger.error(
                "Sandbox order Telegram notification raised | error_type=%s signal_id=%s",
                type(exc).__name__, state.get("signal_id"),
            )
            outcomes = {"group": False, "private": False}
        for audience in ("group", "private"):
            outcome = outcomes.get(audience)
            if outcome is None:
                notification[f"{audience}_skipped"] = True
            elif outcome is True:
                notification[f"{audience}_delivered"] = True
        group_complete = notification.get("group_delivered") or notification.get("group_skipped")
        private_complete = notification.get("private_delivered") or notification.get("private_skipped")
        notification["status"] = "delivered" if group_complete and private_complete else "pending"
        notification["updated_at_ist"] = datetime.now(IST).isoformat()
        if notification["status"] == "delivered":
            logger.info(
                "Sandbox order Telegram notification completed | group=%s private=%s attempts=%d signal_id=%s",
                "delivered" if notification.get("group_delivered") else "skipped",
                "delivered" if notification.get("private_delivered") else "skipped",
                notification["attempts"], state.get("signal_id"),
            )
        else:
            logger.warning(
                "Sandbox order Telegram notification incomplete | group=%s private=%s attempt=%d/%d signal_id=%s",
                notification.get("group_delivered"), notification.get("private_delivered"),
                notification["attempts"], MAX_ORDER_NOTIFICATION_ATTEMPTS, state.get("signal_id"),
            )
        _save_state(state)
        return notification

    def place_for_final_summary(self, summary: dict | None) -> dict:
        if not SANDBOX_ORDERS_ENABLED:
            return {"status": "disabled"}

        if not isinstance(summary, dict) or summary.get("status") != "finalized":
            return {"status": "summary_not_finalized"}

        signals = summary.get("signals") or []
        latest_by_role: dict[str, tuple[datetime, dict]] = {}

        for record in signals:
            if not isinstance(record, dict):
                continue
            if str(record.get("interval") or "").lower() != "1m":
                continue

            role = str(record.get("leg_role") or "").lower()
            side = str(record.get("signal") or "").upper()
            if role not in {"isolated", "opposite"} or side not in {"BUY", "SELL"}:
                continue

            try:
                signal_time = _parse_signal_time(record.get("signal_time_ist"))
            except (TypeError, ValueError):
                logger.warning(
                    "Ignoring sandbox candidate with invalid signal time | signal_id=%s",
                    record.get("signal_id"),
                )
                continue

            previous = latest_by_role.get(role)
            if previous is None or signal_time > previous[0]:
                latest_by_role[role] = (signal_time, record)

        if not latest_by_role:
            logger.info("No confirmed 1-minute isolated/opposite signal; sandbox order skipped")
            return {"status": "no_signal"}

        # Compare the most recent signal from each leg, then select the
        # chronologically latest of those two candidates.
        selected_time, selected_signal = max(
            latest_by_role.values(),
            key=lambda item: (
                item[0],
                str(item[1].get("leg_role") or ""),
                str(item[1].get("signal_id") or ""),
            ),
        )

        signal_role = str(selected_signal.get("leg_role") or "").lower()
        signal_side = str(selected_signal.get("signal") or "").upper()

        # BUY uses the instrument that generated the signal.
        # SELL uses the other instrument in the isolated pair.
        selected_role = (
            signal_role if signal_side == "BUY"
            else ("opposite" if signal_role == "isolated" else "isolated")
        )

        instruments = selected_signal.get("instruments") or {}
        selected_leg = dict(instruments.get(selected_role) or {})
        option_type = str(selected_leg.get("option_type") or "").strip().lower()

        if option_type not in {"ce", "pe"}:
            logger.error(
                "Sandbox order skipped: selected leg has no valid option_type | "
                "signal_id=%s selected_role=%s selected_leg=%s",
                selected_signal.get("signal_id"),
                selected_role,
                selected_leg.get("instrument_key"),
            )
            return {
                "status": "missing_option_type",
                "signal_id": selected_signal.get("signal_id"),
                "selected_role": selected_role,
            }

        trade_date = str(
            selected_signal.get("trade_date_ist")
            or selected_time.date().isoformat()
        )

        with _ORDER_LOCK:
            state = _load_state(trade_date)
            if state.get("status") in {"attempting", "placed", "failed"}:
                if state.get("status") == "placed":
                    # Retry failed Telegram deliveries on later summary cycles;
                    # the persisted order state prevents a duplicate API order.
                    self._deliver_order_notification(state)
                logger.info(
                    "Sandbox order already attempted for %s | status=%s signal_id=%s",
                    trade_date,
                    state.get("status"),
                    state.get("signal_id"),
                )
                return {
                    "status": "already_attempted",
                    "previous_status": state.get("status"),
                    "signal_id": state.get("signal_id"),
                }

            # Persist the attempt before making the external request. This
            # prevents a scheduler retry/restart from blindly submitting a
            # duplicate if the remote request succeeded but the process died
            # before receiving or recording its response.
            state.update({
                "status": "attempting",
                "attempted_at_ist": datetime.now(IST).isoformat(),
                "signal_id": selected_signal.get("signal_id"),
                "signal_time_ist": selected_signal.get("signal_time_ist"),
                "signal_role": signal_role,
                "signal": signal_side,
                "selected_role": selected_role,
                "selected_instrument_key": selected_leg.get("instrument_key"),
                "selected_trading_symbol": selected_leg.get("trading_symbol"),
                "option_type": option_type,
            })
            _save_state(state)

            payload = {"option_type": option_type}
            try:
                result = place_sandbox_order(payload)
            except Exception:
                logger.exception(
                    "Sandbox order orchestration raised | signal_id=%s",
                    selected_signal.get("signal_id"),
                )
                result = None

            state["completed_at_ist"] = datetime.now(IST).isoformat()
            state["status"] = "placed" if result is not None else "failed"
            if result is not None:
                state["response"] = result
                signal_leg = dict(instruments.get(signal_role) or {})
                state["notification_context"] = {
                    "trade_date_ist": trade_date,
                    "execution_time_ist": state["completed_at_ist"],
                    "signal": signal_side,
                    "signal_role": signal_role,
                    "signal_leg": signal_leg,
                    "signal_time_ist": selected_signal.get("signal_time_ist"),
                    "signal_close_price": selected_signal.get("close_price"),
                    "signal_interval": selected_signal.get("interval"),
                    "signal_id": selected_signal.get("signal_id"),
                    "selected_role": selected_role,
                    "selected_leg": selected_leg,
                    "option_type": option_type,
                    "calculation": selected_signal.get("calculation") or {},
                    "response": result,
                }
                logger.info(
                    "Sandbox order submitted | signal=%s signal_role=%s selected_role=%s "
                    "option_type=%s signal_time=%s signal_id=%s",
                    signal_side,
                    signal_role,
                    selected_role,
                    option_type,
                    selected_signal.get("signal_time_ist"),
                    selected_signal.get("signal_id"),
                )
            else:
                logger.error(
                    "Sandbox order attempt returned no response; automatic retry suppressed "
                    "to avoid duplicate orders | signal_id=%s",
                    selected_signal.get("signal_id"),
                )
            _save_state(state)
            if result is not None:
                self._deliver_order_notification(state)

            return {
                "status": state["status"],
                "signal_id": selected_signal.get("signal_id"),
                "signal_time_ist": selected_signal.get("signal_time_ist"),
                "signal": signal_side,
                "signal_role": signal_role,
                "selected_role": selected_role,
                "option_type": option_type,
                "result": result,
                "telegram_notification": state.get("telegram_notification"),
            }


_service = SandboxOrderService()


def place_sandbox_order_for_final_summary(summary: dict | None) -> dict:
    """Public integration point used after the time-window summary is frozen."""
    return _service.place_for_final_summary(summary)
