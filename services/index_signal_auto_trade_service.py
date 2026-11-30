"""Daily idempotent NIFTY CE/PE Supertrend evaluation and option execution.

The job reuses the same Python services behind the internal Supertrend endpoint
and external place-service route. It deliberately does not make HTTP loopback
calls: api_token authenticates external HTTP clients, while the broker token is
loaded from MongoDB by the existing order service.
"""
from __future__ import annotations

from datetime import datetime, time
from html import escape
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from pymongo.errors import DuplicateKeyError

from core.config import (
    BUGDET_MAX,
    BUGDET_MIN,
    INDEX_SIGNAL_AUTO_TRADE_ENABLED,
    INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY,
    INDEX_SIGNAL_AUTO_TRADE_WINDOW_END,
    INDEX_SIGNAL_AUTO_TRADE_WINDOW_START,
    TRADING_ENABLED,
    TIMEZONE,
    UPSTOX_SANDBOX,
    get_index_signal_auto_trade_collection,
)
from core.logger import get_logger
from core.telegram_notifier import send_telegram_message
from sandbox_services.budget_option_order_service import place_option_orders_by_budget
from services.index_supertrend_service import get_index_ce_pe_supertrend

logger = get_logger(__file__)


def _local_datetime(value: datetime | None = None) -> datetime:
    tz = ZoneInfo(TIMEZONE)
    current = value or datetime.now(tz)
    return current.replace(tzinfo=tz) if current.tzinfo is None else current.astimezone(tz)


def _parse_signal_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    tz = ZoneInfo(TIMEZONE)
    return parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed.astimezone(tz)


def _signal_window() -> tuple[time, time]:
    try:
        start = time.fromisoformat(INDEX_SIGNAL_AUTO_TRADE_WINDOW_START)
        end = time.fromisoformat(INDEX_SIGNAL_AUTO_TRADE_WINDOW_END)
    except ValueError as exc:
        raise ValueError("Signal window settings must use valid HH:MM:SS values.") from exc
    if start > end:
        raise ValueError("Signal window start must not be later than its end.")
    return start, end


def _evaluate_leg(
    side: str,
    payload: dict[str, Any],
    *,
    trade_date,
    now: datetime,
    window_start: time,
    window_end: time,
) -> dict[str, Any]:
    contracts = payload.get("contracts") or {}
    leg = contracts.get(side) if isinstance(contracts, dict) else None
    leg = leg if isinstance(leg, dict) else {}
    raw = leg.get("last_signal")
    raw = raw if isinstance(raw, dict) else {}

    signal_type = str(raw.get("signal_type") or "").strip().upper()
    timestamp = _parse_signal_timestamp(raw.get("time"))
    result = {
        "option_type": side,
        "signal_type": signal_type if signal_type in {"BULLISH", "BEARISH"} else None,
        "price": raw.get("price"),
        "time": timestamp.isoformat(timespec="seconds") if timestamp else raw.get("time"),
        "eligible": False,
        "reason": None,
    }

    if signal_type not in {"BULLISH", "BEARISH"}:
        result["reason"] = "NO_SIGNAL"
    elif timestamp is None:
        result["reason"] = "INVALID_OR_MISSING_SIGNAL_TIME"
    elif timestamp.date() != trade_date:
        result["reason"] = "SIGNAL_NOT_FROM_TODAY"
    elif timestamp > now:
        result["reason"] = "SIGNAL_TIMESTAMP_IN_FUTURE"
    elif not (window_start <= timestamp.time().replace(tzinfo=None) <= window_end):
        result["reason"] = "OUTSIDE_SIGNAL_WINDOW"
    else:
        result["eligible"] = True
        result["reason"] = "FRESH_SIGNAL"
    return result


def _select_option_side(ce: dict[str, Any], pe: dict[str, Any]) -> tuple[str | None, str]:
    """Return a side only for clear bullish option-premium direction."""
    ce_signal = ce.get("signal_type") if ce.get("eligible") else None
    pe_signal = pe.get("signal_type") if pe.get("eligible") else None

    if ce_signal and pe_signal:
        if ce_signal == "BULLISH" and pe_signal == "BEARISH":
            return "CE", "CE_BULLISH_AND_PE_BEARISH"
        if ce_signal == "BEARISH" and pe_signal == "BULLISH":
            return "PE", "CE_BEARISH_AND_PE_BULLISH"
        return None, "BOTH_SIGNALS_NOT_DIRECTIONALLY_ALIGNED"

    if ce_signal == "BULLISH":
        return "CE", "ONLY_CE_HAS_FRESH_BULLISH_SIGNAL"
    if pe_signal == "BULLISH":
        return "PE", "ONLY_PE_HAS_FRESH_BULLISH_SIGNAL"
    if ce_signal or pe_signal:
        return None, "BEARISH_SIGNAL_WITHOUT_BULLISH_CONFIRMATION"
    return None, "NO_FRESH_SIGNAL_IN_CONFIGURED_WINDOW"


def _snapshot(payload: dict[str, Any], signals: dict[str, Any]) -> dict[str, Any]:
    contracts = payload.get("contracts") or {}
    compact: dict[str, Any] = {}
    for side in ("CE", "PE"):
        leg = contracts.get(side) if isinstance(contracts, dict) else None
        leg = leg if isinstance(leg, dict) else {}
        compact[side] = {
            "contract": leg.get("contract") if isinstance(leg.get("contract"), dict) else {},
            "last_signal": signals.get(side),
        }
    return {
        "underlying": payload.get("underlying") if isinstance(payload.get("underlying"), dict) else {},
        "expiry_used": payload.get("expiry_used"),
        "contracts": compact,
    }


def _order_ids(execution: dict[str, Any]) -> list[str]:
    result: list[str] = []
    for row in execution.get("placement_results") or []:
        order = row.get("order_response") if isinstance(row, dict) else None
        response = order.get("response") if isinstance(order, dict) else None
        data = response.get("data") if isinstance(response, dict) else None
        if isinstance(data, dict):
            order_id = data.get("order_id") or data.get("orderId")
            if order_id:
                result.append(str(order_id))
    return result


def _telegram_message(
    *,
    now: datetime,
    status: str,
    signals: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    decision: dict[str, Any] | None = None,
    execution: dict[str, Any] | None = None,
    note: str | None = None,
    error: str | None = None,
) -> str:
    def safe(value: Any) -> str:
        return escape(str(value if value not in (None, "") else "—"))

    signals, snapshot = signals or {}, snapshot or {}
    decision, execution = decision or {}, execution or {}
    underlying = snapshot.get("underlying") or {}
    ce, pe = signals.get("CE") or {}, signals.get("PE") or {}

    def leg_line(leg: dict[str, Any]) -> str:
        kind = leg.get("signal_type")
        icon = "🟢" if kind == "BULLISH" else "🔴" if kind == "BEARISH" else "⚪"
        price = f"₹{leg['price']}" if leg.get("price") is not None else "—"
        return (
            f"{icon} <b>{safe(leg.get('option_type'))}</b> · {safe(kind or 'NO SIGNAL')}"
            f" · {safe(price)} · {safe(leg.get('time'))}"
            f" · <i>{safe(leg.get('reason') or 'not evaluated')}</i>"
        )

    lines = [
        "🧭 <b>NIFTY SUPERTREND AUTO-EXECUTION</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📅 <b>Date:</b> {safe(now.date().isoformat())}",
        f"⏱ <b>Evaluation:</b> {safe(now.strftime('%H:%M:%S'))} IST",
        f"📍 <b>Status:</b> {safe(status)}",
    ]
    if snapshot:
        lines.extend([
            "",
            "📊 <b>MARKET SNAPSHOT</b>",
            f"Spot: <b>{safe(underlying.get('spot_price'))}</b>",
            f"ATM strike: <b>{safe(underlying.get('normalized_strike'))}</b>",
            f"Expiry: <b>{safe(snapshot.get('expiry_used'))}</b>",
        ])
    if signals:
        lines.extend(["", "🔎 <b>CONFIRMED SIGNALS</b>", leg_line(ce), leg_line(pe)])
    if decision:
        lines.extend([
            "",
            "🧠 <b>DECISION</b>",
            f"Selected side: <b>{safe(decision.get('option_type') or 'NO TRADE')}</b>",
            f"Rule: {safe(decision.get('rule'))}",
        ])
    if execution:
        selected = execution.get("selected_instrument") or {}
        budget = execution.get("budget_range") or {}
        lines.extend([
            "",
            "💰 <b>ORDER EXECUTION</b>",
            f"Result: <b>{safe(execution.get('status'))}</b>",
            f"Contract: {safe(selected.get('trading_symbol') or selected.get('instrument_key'))}",
            f"Premium filter: ₹{safe(budget.get('min'))} – ₹{safe(budget.get('max'))}",
            f"Order ID(s): {safe(', '.join(_order_ids(execution)) or 'not returned')}",
            f"Successful / failed: {safe(execution.get('successful_orders', 0))} / {safe(execution.get('failed_orders', 0))}",
        ])
    if note:
        lines.extend(["", f"ℹ️ {safe(note)}"])
    if error:
        lines.extend(["", f"❌ <b>Error:</b> {safe(error[:600])}"])
    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━",
        f"Environment: <b>{'SANDBOX' if UPSTOX_SANDBOX else 'LIVE'}</b>",
    ])
    return "\n".join(lines)


def _persist_outcome(collection: Any, *, trade_date: str, run_id: str, outcome: dict[str, Any]) -> None:
    """Update the claimed daily record. Never release the claim after an attempt."""
    try:
        collection.update_one(
            {"_id": trade_date, "run_id": run_id},
            {"$set": {
                "status": outcome.get("task_status"),
                "finished_at": _local_datetime(),
                "outcome": outcome,
            }},
            upsert=False,
        )
    except Exception:
        logger.exception("Could not persist index auto-trade outcome | date=%s", trade_date)


def run_daily_index_signal_auto_trade(
    *,
    now: datetime | None = None,
    state_collection: Any | None = None,
) -> dict[str, Any]:
    """Evaluate one day's signals and attempt at most one BUY order."""
    if not INDEX_SIGNAL_AUTO_TRADE_ENABLED:
        return {"task_status": "DISABLED", "reason": "INDEX_SIGNAL_AUTO_TRADE_ENABLED=false"}

    local_now = _local_datetime(now)
    trade_date = local_now.date().isoformat()
    collection = (
        state_collection
        if state_collection is not None
        else get_index_signal_auto_trade_collection()
    )
    run_id = uuid4().hex

    try:
        collection.insert_one({
            "_id": trade_date,
            "run_id": run_id,
            "status": "RUNNING",
            "started_at": local_now,
            "underlying_key": INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY,
        })
    except DuplicateKeyError:
        try:
            existing = collection.find_one({"_id": trade_date}) or {}
        except Exception:
            logger.exception("Could not inspect existing index auto-trade record")
            existing = {}
        logger.warning(
            "Index signal auto-trade skipped; today's run already claimed | date=%s | status=%s",
            trade_date,
            existing.get("status", "UNKNOWN"),
        )
        return {
            "task_status": "ALREADY_PROCESSED",
            "trade_date": trade_date,
            "existing_status": existing.get("status"),
        }
    except Exception as exc:
        logger.exception("Could not acquire daily index auto-trade lock; order blocked")
        send_telegram_message(
            _telegram_message(
                now=local_now,
                status="BLOCKED",
                error=f"Daily MongoDB execution lock unavailable ({type(exc).__name__}).",
            ),
            parse_mode="HTML",
        )
        return {"task_status": "BLOCKED", "step": "IDEMPOTENCY_GUARD", "error": type(exc).__name__}

    outcome: dict[str, Any] = {
        "task_status": "FAILED",
        "trade_date": trade_date,
        "run_id": run_id,
    }
    signals: dict[str, Any] = {}
    snapshot: dict[str, Any] = {}
    decision: dict[str, Any] = {}
    execution: dict[str, Any] = {}

    try:
        window_start, window_end = _signal_window()
        payload = get_index_ce_pe_supertrend(INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY)
        if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
            raise RuntimeError("Index Supertrend service did not return status=SUCCESS.")

        signals = {
            side: _evaluate_leg(
                side,
                payload,
                trade_date=local_now.date(),
                now=local_now,
                window_start=window_start,
                window_end=window_end,
            )
            for side in ("CE", "PE")
        }
        snapshot = _snapshot(payload, signals)
        selected_side, rule = _select_option_side(signals["CE"], signals["PE"])
        decision = {
            "option_type": selected_side,
            "rule": rule,
            "signal_window": {
                "start": INDEX_SIGNAL_AUTO_TRADE_WINDOW_START,
                "end": INDEX_SIGNAL_AUTO_TRADE_WINDOW_END,
                "timezone": TIMEZONE,
            },
        }

        if selected_side is None:
            outcome.update({
                "task_status": "NO_TRADE",
                "reason": rule,
                "signals": signals,
                "market_snapshot": snapshot,
                "decision": decision,
            })
        elif not TRADING_ENABLED:
            outcome.update({
                "task_status": "BLOCKED",
                "reason": "TRADING_ENABLED=false; the global order kill switch blocked execution.",
                "signals": signals,
                "market_snapshot": snapshot,
                "decision": decision,
            })
        else:
            # This is the Python service behind /orders/place-service. Its
            # HTTP api_token is not needed for a trusted in-process call.
            underlying_info = payload.get("underlying")
            underlying_info = underlying_info if isinstance(underlying_info, dict) else {}
            execution = place_option_orders_by_budget(
                underlying_key=underlying_info.get(
                    "instrument_key", INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY
                ),
                budget_min=BUGDET_MIN,
                budget_max=BUGDET_MAX,
                option_type=selected_side,
                expiry=payload.get("expiry_used"),
                execute=True,
                max_orders=1,
                lot=1,
                transaction_type="BUY",
                product="D",
                order_type="MARKET",
                validity="DAY",
                is_amo=False,
                tag="IDXST",
                slice_order=True,
                strict_lot_size=True,
            )
            if not isinstance(execution, dict):
                raise RuntimeError("Budget option-order service returned an invalid response.")
            order_status = str(execution.get("status") or "").upper()
            if order_status in {"SUCCESS", "PARTIAL_SUCCESS"}:
                task_status = "ORDER_SUBMITTED"
                reason = "Broker accepted the order request; acceptance does not mean the order has filled."
            else:
                task_status = "ORDER_FAILED"
                error = execution.get("error")
                reason = error.get("message") if isinstance(error, dict) else (
                    f"Order service returned {order_status or 'UNKNOWN'}."
                )
            outcome.update({
                "task_status": task_status,
                "reason": reason,
                "signals": signals,
                "market_snapshot": snapshot,
                "decision": decision,
                "execution": execution,
            })

        _persist_outcome(collection, trade_date=trade_date, run_id=run_id, outcome=outcome)
        send_telegram_message(
            _telegram_message(
                now=local_now,
                status=outcome["task_status"],
                signals=signals,
                snapshot=snapshot,
                decision=decision,
                execution=execution,
                note=outcome.get("reason"),
            ),
            parse_mode="HTML",
        )
        logger.info(
            "Index Supertrend auto-trade complete | date=%s | status=%s | selected_side=%s",
            trade_date, outcome["task_status"], decision.get("option_type"),
        )
        return outcome

    except Exception as exc:
        logger.exception("Daily index Supertrend auto-trade failed")
        outcome.update({
            "task_status": "FAILED",
            "step": "SIGNAL_EVALUATION_OR_EXECUTION",
            "error": {"type": type(exc).__name__, "message": str(exc)[:1000]},
            "signals": signals,
            "market_snapshot": snapshot,
            "decision": decision,
            "execution": execution or None,
        })
        _persist_outcome(collection, trade_date=trade_date, run_id=run_id, outcome=outcome)
        send_telegram_message(
            _telegram_message(
                now=local_now,
                status="FAILED",
                signals=signals,
                snapshot=snapshot,
                decision=decision,
                execution=execution,
                error=f"{type(exc).__name__}: {str(exc)[:500]}",
            ),
            parse_mode="HTML",
        )
        return outcome
