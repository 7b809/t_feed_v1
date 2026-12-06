"""Daily idempotent NIFTY CE/PE Supertrend evaluation and option execution.

The job reuses the same Python services behind the internal Supertrend endpoint
and external place-service route. It deliberately does not make HTTP loopback
calls: api_token authenticates external HTTP clients, while the broker token is
loaded from MongoDB by the existing order service.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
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
    INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_END,
    INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_START,
    INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_END,
    INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_START,
    TRADING_ENABLED,
    TIMEZONE,
    UPSTOX_SANDBOX,
    get_index_signal_auto_trade_collection,
)
from core.logger import get_logger
from core.telegram_notifier import send_telegram_message
from sandbox_services.budget_option_order_service import place_option_orders_by_budget
from services.index_supertrend_service import get_index_ce_pe_supertrend
from services.daily_supertrend_report_service import persist_daily_report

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


def _signal_window(start_value: str, end_value: str, *, instrument_label: str) -> tuple[time, time]:
    try:
        start = time.fromisoformat(start_value)
        end = time.fromisoformat(end_value)
    except ValueError as exc:
        raise ValueError(f"{instrument_label} signal-window settings must use valid HH:MM:SS values.") from exc
    if start > end:
        raise ValueError(f"{instrument_label} signal-window start must not be later than its end.")
    return start, end


def _evaluate_signal(instrument: str, raw_signal: Any, *, trade_date, now: datetime, window_start: time, window_end: time) -> dict[str, Any]:
    raw = raw_signal if isinstance(raw_signal, dict) else {}
    signal_type = str(raw.get("signal_type") or "").strip().upper()
    timestamp = _parse_signal_timestamp(raw.get("time"))
    # Supertrend timestamps identify the one-minute candle OPEN. A signal is
    # confirmed when that candle closes one minute later; filter by that time.
    confirmed_at = timestamp + timedelta(minutes=1) if timestamp else None
    result = {
        "instrument": instrument,
        "option_type": instrument if instrument in {"CE", "PE"} else None,
        "signal_type": signal_type if signal_type in {"BULLISH", "BEARISH"} else None,
        "price": raw.get("price"),
        "time": timestamp.isoformat(timespec="seconds") if timestamp else raw.get("time"),
        "confirmed_at": confirmed_at.isoformat(timespec="seconds") if confirmed_at else None,
        "eligible": False,
        "freshness": "NO_SIGNAL",
        "reason": "NO_SIGNAL_AVAILABLE",
    }
    if signal_type not in {"BULLISH", "BEARISH"}:
        return result
    if timestamp is None:
        result.update({"freshness": "UNVERIFIED", "reason": "INVALID_OR_MISSING_SIGNAL_TIME"})
    elif confirmed_at > now:
        result.update({"freshness": "UNVERIFIED", "reason": "SIGNAL_NOT_YET_CONFIRMED"})
    elif confirmed_at.date() != trade_date:
        result.update({"freshness": "PREVIOUS", "reason": "SIGNAL_NOT_FROM_TODAY"})
    elif not (window_start <= confirmed_at.time().replace(tzinfo=None) <= window_end):
        result.update({"freshness": "PREVIOUS", "reason": "OUTSIDE_SIGNAL_WINDOW"})
    else:
        result.update({"eligible": True, "freshness": "FRESH", "reason": "FRESH_SIGNAL"})
    return result


def _evaluate_signal_history(
    instrument: str,
    raw_history: Any,
    raw_latest: Any,
    *,
    trade_date,
    now: datetime,
    window_start: time,
    window_end: time,
) -> dict[str, Any]:
    """Choose latest transition in-window, or report the latest available one.

    A newer transition after the index window closes must not hide an earlier
    transition that was confirmed within that instrument's own window.
    """
    candidates = [
        item for item in (raw_history if isinstance(raw_history, list) else [])
        if isinstance(item, dict)
    ]
    if isinstance(raw_latest, dict):
        candidates.append(raw_latest)

    evaluated = [
        _evaluate_signal(
            instrument, item, trade_date=trade_date, now=now,
            window_start=window_start, window_end=window_end,
        )
        for item in candidates
    ]
    fresh = [item for item in evaluated if item.get("eligible")]
    if fresh:
        return max(fresh, key=lambda item: item.get("confirmed_at") or "")
    if evaluated:
        return max(evaluated, key=lambda item: item.get("confirmed_at") or "")
    return _evaluate_signal(
        instrument, None, trade_date=trade_date, now=now,
        window_start=window_start, window_end=window_end,
    )

def _evaluate_leg(side: str, payload: dict[str, Any], *, trade_date, now: datetime, window_start: time, window_end: time) -> dict[str, Any]:
    contracts = payload.get("contracts") or {}
    leg = contracts.get(side) if isinstance(contracts, dict) else None
    leg = leg if isinstance(leg, dict) else {}
    return _evaluate_signal_history(
        side,
        leg.get("signal_history"),
        leg.get("last_signal"),
        trade_date=trade_date,
        now=now,
        window_start=window_start,
        window_end=window_end,
    )


def _evaluate_underlying(payload: dict[str, Any], *, trade_date, now: datetime, window_start: time, window_end: time) -> dict[str, Any]:
    underlying = payload.get("underlying")
    underlying = underlying if isinstance(underlying, dict) else {}
    result = _evaluate_signal_history(
        "INDEX",
        underlying.get("signal_history"),
        underlying.get("last_signal"),
        trade_date=trade_date,
        now=now,
        window_start=window_start,
        window_end=window_end,
    )
    if underlying.get("supertrend_status") == "UNAVAILABLE":
        result.update({"eligible": False, "freshness": "UNAVAILABLE", "reason": underlying.get("supertrend_error") or "INDEX_CANDLE_DATA_UNAVAILABLE"})
    return result

def _directional_vote(instrument: str, signal: dict[str, Any]) -> str | None:
    """Map one FRESH Supertrend transition to a CE or PE directional vote.

    NIFTY and CE bullish transitions support CE; their bearish transitions
    support PE. PE premium direction is inverted: bullish supports PE and
    bearish supports CE. Previous/unavailable/unverified signals never vote.
    """
    if not isinstance(signal, dict) or signal.get("eligible") is not True:
        return None

    signal_type = str(signal.get("signal_type") or "").strip().upper()
    if signal_type not in {"BULLISH", "BEARISH"}:
        return None

    if instrument == "PE":
        return "PE" if signal_type == "BULLISH" else "CE"
    return "CE" if signal_type == "BULLISH" else "PE"


def _collect_directional_votes(signals: dict[str, Any]) -> dict[str, Any]:
    """Collect one possible fresh vote from each of NIFTY, ATM CE and ATM PE."""
    votes: dict[str, list[str]] = {"CE": [], "PE": []}
    by_instrument: list[dict[str, Any]] = []
    for instrument in ("INDEX", "CE", "PE"):
        signal = signals.get(instrument)
        signal = signal if isinstance(signal, dict) else {}
        vote = _directional_vote(instrument, signal)
        if vote:
            votes[vote].append(instrument)
        by_instrument.append({
            "instrument": instrument,
            "signal_type": signal.get("signal_type"),
            "freshness": signal.get("freshness") or "NO_SIGNAL",
            "vote": vote,
            "counted": vote is not None,
        })

    return {
        "vote_counts": {"CE": len(votes["CE"]), "PE": len(votes["PE"])},
        "votes": votes,
        "by_instrument": by_instrument,
        "fresh_vote_count": len(votes["CE"]) + len(votes["PE"]),
        "required_votes": 2,
        "total_instruments": 3,
    }


def _select_option_side(
    index: dict[str, Any],
    ce: dict[str, Any],
    pe: dict[str, Any],
) -> tuple[str | None, str]:
    """Select a side only when at least two of the three fresh votes agree."""
    summary = _collect_directional_votes({"INDEX": index, "CE": ce, "PE": pe})
    ce_votes = summary["vote_counts"]["CE"]
    pe_votes = summary["vote_counts"]["PE"]

    if ce_votes >= 2:
        confirmations = "THREE" if ce_votes == 3 else "TWO"
        return "CE", f"{confirmations}_OF_THREE_CONFIRMATION_CE"
    if pe_votes >= 2:
        confirmations = "THREE" if pe_votes == 3 else "TWO"
        return "PE", f"{confirmations}_OF_THREE_CONFIRMATION_PE"

    if summary["fresh_vote_count"] < 2:
        return None, "INSUFFICIENT_FRESH_CONFIRMATIONS"
    return None, "NO_DIRECTIONAL_MAJORITY"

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
        "underlying_signal": signals.get("INDEX"),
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


def _telegram_message(*, now: datetime, status: str, signals: dict[str, Any] | None = None, snapshot: dict[str, Any] | None = None, decision: dict[str, Any] | None = None, execution: dict[str, Any] | None = None, note: str | None = None, error: str | None = None) -> str:
    def safe(value: Any) -> str:
        return escape(str(value if value not in (None, "") else "—"))

    signals, snapshot = signals or {}, snapshot or {}
    decision, execution = decision or {}, execution or {}
    underlying = snapshot.get("underlying") or {}
    index_signal = signals.get("INDEX") or {}
    ce, pe = signals.get("CE") or {}, signals.get("PE") or {}

    def signal_line(label: str, signal: dict[str, Any]) -> str:
        kind = signal.get("signal_type")
        icon = "🟢" if kind == "BULLISH" else "🔴" if kind == "BEARISH" else "⚪"
        price = f"₹{signal['price']}" if signal.get("price") is not None else "—"
        freshness = signal.get("freshness") or "NOT_EVALUATED"
        confirmed_at = signal.get("confirmed_at") or signal.get("time") or "—"
        return f"{icon} <b>{safe(label)}</b> · {safe(kind or 'NO SIGNAL')} · <b>{safe(freshness)}</b> · {safe(price)} · Confirmed {safe(confirmed_at)}"

    index_label = underlying.get("symbol") or underlying.get("instrument_key") or "NIFTY"
    lines = [
        "🧭 <b>DAILY SUPERTREND SIGNAL REPORT</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📅 <b>Date:</b> {safe(now.date().isoformat())}",
        f"⏱ <b>Evaluation:</b> {safe(now.strftime('%H:%M:%S'))} IST",
        f"📍 <b>Task status:</b> {safe(status)}",
        "",
        "📊 <b>MARKET SNAPSHOT</b>",
        f"Underlying: <b>{safe(index_label)}</b>",
        f"Spot: <b>{safe(underlying.get('spot_price'))}</b>",
        f"ATM strike: <b>{safe(underlying.get('normalized_strike'))}</b>",
        f"Expiry: <b>{safe(snapshot.get('expiry_used'))}</b>",
        "",
        "🔎 <b>LATEST SUPERTREND SIGNALS</b>",
        signal_line(index_label, index_signal),
        signal_line("ATM CE", ce),
        signal_line("ATM PE", pe),
        "",
        "ℹ️ Each FRESH NIFTY, ATM CE and ATM PE signal casts one directional vote. PREVIOUS, NO SIGNAL, UNVERIFIED and UNAVAILABLE signals do not count.",
        "⏱ Market timing: NIFTY spot reference session closes at 15:30 IST. NSE index options use expiry-aware derivatives cutoffs: 15:45 IST for non-expiring contracts and 15:30 IST for contracts expiring that day, effective 2026-12-07 (previous schedule: 15:40 IST).",
        "ℹ️ The index and option signal windows shown below are evaluated separately; the spot index does not generate fresh candles after its session close.",
    ]
    if decision:
        windows = decision.get("signal_windows") or {}
        index_window = windows.get("index") or {}
        option_window = windows.get("options") or {}
        vote_summary = decision.get("vote_summary") or {}
        vote_counts = vote_summary.get("vote_counts") or {}
        vote_rows = {
            row.get("instrument"): row
            for row in (vote_summary.get("by_instrument") or [])
            if isinstance(row, dict)
        }

        def vote_label(instrument: str) -> str:
            row = vote_rows.get(instrument) or {}
            if row.get("vote"):
                return str(row["vote"])
            return f"NOT COUNTED ({row.get('freshness') or 'NO_SIGNAL'})"

        lines.extend([
            "",
            "🧠 <b>OPTION EXECUTION DECISION</b>",
            f"Selected side: <b>{safe(decision.get('option_type') or 'NO TRADE')}</b>",
            f"Rule: {safe(decision.get('rule'))}",
            f"Fresh votes: CE {safe(vote_counts.get('CE', 0))}/3 · PE {safe(vote_counts.get('PE', 0))}/3",
            (
                f"Votes: {safe(index_label)} → {safe(vote_label('INDEX'))} · "
                f"ATM CE → {safe(vote_label('CE'))} · ATM PE → {safe(vote_label('PE'))}"
            ),
            f"Index window: {safe(index_window.get('start'))}–{safe(index_window.get('end'))} IST",
            f"Option window: {safe(option_window.get('start'))}–{safe(option_window.get('end'))} IST",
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
    lines.extend(["━━━━━━━━━━━━━━━━━━━━", f"Environment: <b>{'SANDBOX' if UPSTOX_SANDBOX else 'LIVE'}</b>"])
    return "\n".join(lines)

def _send_report_notification(report_text: str, *, trade_date: str) -> None:
    """Send the already-persisted report without changing its trading outcome."""
    try:
        send_telegram_message(report_text, parse_mode="HTML")
    except Exception:
        logger.exception(
            "Telegram delivery failed after daily report persistence | date=%s",
            trade_date,
        )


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
        index_window_start, index_window_end = _signal_window(
            INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_START,
            INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_END,
            instrument_label="underlying index",
        )
        option_window_start, option_window_end = _signal_window(
            INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_START,
            INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_END,
            instrument_label="option",
        )
        payload = get_index_ce_pe_supertrend(
            INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY,
            include_signal_history=True,
        )
        if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
            raise RuntimeError("Index/option Supertrend service did not return status=SUCCESS.")

        signals = {
            "INDEX": _evaluate_underlying(
                payload,
                trade_date=local_now.date(),
                now=local_now,
                window_start=index_window_start,
                window_end=index_window_end,
            ),
            **{
                side: _evaluate_leg(
                    side,
                    payload,
                    trade_date=local_now.date(),
                    now=local_now,
                    window_start=option_window_start,
                    window_end=option_window_end,
                )
                for side in ("CE", "PE")
            },
        }
        snapshot = _snapshot(payload, signals)
        # Each of the three FRESH instrument signals contributes one directional vote.
        vote_summary = _collect_directional_votes(signals)
        selected_side, rule = _select_option_side(
            signals["INDEX"], signals["CE"], signals["PE"]
        )
        decision = {
            "option_type": selected_side,
            "rule": rule,
            "vote_summary": vote_summary,
            "signal_windows": {
                "index": {
                    "start": INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_START,
                    "end": INDEX_SIGNAL_AUTO_TRADE_INDEX_WINDOW_END,
                },
                "options": {
                    "start": INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_START,
                    "end": INDEX_SIGNAL_AUTO_TRADE_OPTION_WINDOW_END,
                },
                "timezone": TIMEZONE,
            },
            "execution_basis": "FRESH_THREE_INSTRUMENT_MAJORITY",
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
        report_text = _telegram_message(
            now=local_now,
            status=outcome["task_status"],
            signals=signals,
            snapshot=snapshot,
            decision=decision,
            execution=execution,
            note=outcome.get("reason"),
        )
        persist_daily_report(
            trade_date=trade_date,
            evaluated_at=local_now,
            outcome=outcome,
            signals=signals,
            snapshot=snapshot,
            decision=decision,
            execution=execution,
            report_text=report_text,
            environment="SANDBOX" if UPSTOX_SANDBOX else "LIVE",
        )
        _send_report_notification(report_text, trade_date=trade_date)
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
        report_text = _telegram_message(
            now=local_now,
            status="FAILED",
            signals=signals,
            snapshot=snapshot,
            decision=decision,
            execution=execution,
            error=f"{type(exc).__name__}: {str(exc)[:500]}",
        )
        persist_daily_report(
            trade_date=trade_date,
            evaluated_at=local_now,
            outcome=outcome,
            signals=signals,
            snapshot=snapshot,
            decision=decision,
            execution=execution,
            report_text=report_text,
            environment="SANDBOX" if UPSTOX_SANDBOX else "LIVE",
        )
        _send_report_notification(report_text, trade_date=trade_date)
        return outcome
