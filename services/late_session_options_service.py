"""Late-session NIFTY options strategy evaluation and isolated Telegram report.

This module is intentionally report-only. It evaluates the user's strict
three-leg confirmation, previous-trading-day midpoint targets and exchange
cutoff, but does not submit, modify or exit broker orders. Position status is
reported as NOT_TRACKED until a separately approved position-management
workflow is implemented.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from pymongo.errors import DuplicateKeyError

from core.config import (
    LATE_SESSION_OPTIONS_REPORT_ENABLED,
    LATE_SESSION_OPTIONS_INDEX_WINDOW_START,
    LATE_SESSION_OPTIONS_INDEX_WINDOW_END,
    LATE_SESSION_OPTIONS_OPTION_WINDOW_START,
    LATE_SESSION_OPTIONS_OPTION_WINDOW_END,
    LATE_SESSION_OPTIONS_TIMINGS_EFFECTIVE_DATE,
    LATE_SESSION_OPTIONS_NORMAL_CLOSE,
    LATE_SESSION_OPTIONS_EXPIRY_CLOSE,
    LATE_SESSION_OPTIONS_PREVIOUS_CLOSE,
    INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY,
    TIMEZONE,
    UPSTOX_SANDBOX,
    get_late_session_options_collection,
)
from core.logger import get_logger
from core.telegram_notifier import send_telegram_message
from services.index_supertrend_service import get_index_ce_pe_supertrend
from services.index_candle_service import fetch_merged_one_minute_candles

logger = get_logger(__file__)


def _local_now(value: datetime | None = None) -> datetime:
    tz = ZoneInfo(TIMEZONE)
    current = value or datetime.now(tz)
    return current.replace(tzinfo=tz) if current.tzinfo is None else current.astimezone(tz)


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    tz = ZoneInfo(TIMEZONE)
    return parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed.astimezone(tz)


def _as_time(value: str, label: str) -> time:
    try:
        return time.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must use HH:MM:SS format") from exc


def _evaluate_one_signal(
    instrument: str,
    history: Any,
    latest: Any,
    *,
    trade_date: date,
    now: datetime,
    start: time,
    end: time,
) -> dict[str, Any]:
    candidates = [x for x in history if isinstance(x, dict)] if isinstance(history, list) else []
    if isinstance(latest, dict):
        candidates.append(latest)
    evaluated = []
    for raw in candidates:
        kind = str(raw.get("signal_type") or "").strip().upper()
        stamp = _parse_dt(raw.get("time"))
        confirmed = stamp + timedelta(minutes=1) if stamp else None
        row = {
            "instrument": instrument,
            "signal_type": kind if kind in {"BULLISH", "BEARISH"} else None,
            "price": raw.get("price"),
            "time": stamp.isoformat(timespec="seconds") if stamp else raw.get("time"),
            "confirmed_at": confirmed.isoformat(timespec="seconds") if confirmed else None,
            "eligible": False,
            "freshness": "NO_SIGNAL",
            "reason": "NO_SIGNAL_AVAILABLE",
        }
        if kind not in {"BULLISH", "BEARISH"}:
            evaluated.append(row)
            continue
        if stamp is None:
            row.update(freshness="UNVERIFIED", reason="INVALID_SIGNAL_TIMESTAMP")
        elif confirmed > now:
            row.update(freshness="UNVERIFIED", reason="CANDLE_NOT_CLOSED")
        elif confirmed.date() != trade_date:
            row.update(freshness="PREVIOUS", reason="NOT_TODAY")
        elif not (start <= confirmed.time().replace(tzinfo=None) <= end):
            row.update(freshness="OUTSIDE_WINDOW", reason="OUTSIDE_CONFIGURED_WINDOW")
        else:
            row.update(eligible=True, freshness="FRESH", reason="CONFIRMED_IN_WINDOW")
        evaluated.append(row)

    fresh = [x for x in evaluated if x["eligible"]]
    if fresh:
        return max(fresh, key=lambda x: x.get("confirmed_at") or "")
    if evaluated:
        return max(evaluated, key=lambda x: x.get("confirmed_at") or "")
    return {
        "instrument": instrument, "signal_type": None, "price": None,
        "time": None, "confirmed_at": None, "eligible": False,
        "freshness": "NO_SIGNAL", "reason": "NO_SIGNAL_AVAILABLE",
    }


def _collect_signals(payload: dict[str, Any], now: datetime) -> dict[str, dict[str, Any]]:
    trade_date = now.date()
    index_start = _as_time(LATE_SESSION_OPTIONS_INDEX_WINDOW_START, "index window start")
    index_end = _as_time(LATE_SESSION_OPTIONS_INDEX_WINDOW_END, "index window end")
    option_start = _as_time(LATE_SESSION_OPTIONS_OPTION_WINDOW_START, "option window start")
    option_end = _as_time(LATE_SESSION_OPTIONS_OPTION_WINDOW_END, "option window end")

    underlying = payload.get("underlying") if isinstance(payload.get("underlying"), dict) else {}
    contracts = payload.get("contracts") if isinstance(payload.get("contracts"), dict) else {}
    index = _evaluate_one_signal(
        "NIFTY", underlying.get("signal_history"), underlying.get("last_signal"),
        trade_date=trade_date, now=now, start=index_start, end=index_end,
    )
    if underlying.get("supertrend_status") == "UNAVAILABLE":
        index.update(eligible=False, freshness="UNAVAILABLE",
                     reason=underlying.get("supertrend_error") or "INDEX_DATA_UNAVAILABLE")

    result = {"INDEX": index}
    for side in ("CE", "PE"):
        leg = contracts.get(side) if isinstance(contracts.get(side), dict) else {}
        result[side] = _evaluate_one_signal(
            side, leg.get("signal_history"), leg.get("last_signal"),
            trade_date=trade_date, now=now, start=option_start, end=option_end,
        )
    return result


def _build_analysis_object(
    signals: dict[str, Any],
    underlying: dict[str, Any],
    contracts: dict[str, Any],
) -> dict[str, Any]:
    """Build analysis using actual ATM contract trading symbols from metadata."""
    def signal_value(key: str) -> dict[str, Any]:
        value = signals.get(key)
        return value if isinstance(value, dict) else {}

    def contract_symbol(side: str) -> str | None:
        leg = contracts.get(side)
        leg = leg if isinstance(leg, dict) else {}
        metadata = leg.get("contract")
        metadata = metadata if isinstance(metadata, dict) else {}
        symbol = metadata.get("trading_symbol")
        return str(symbol).strip() if symbol not in (None, "") else None

    nifty = signal_value("INDEX")
    ce = signal_value("CE")
    pe = signal_value("PE")
    return {
        "nifty_symbol": underlying.get("symbol") or "NIFTY",
        "nifty_signal": nifty.get("signal_type"),
        "nifty_price": nifty.get("price"),
        "nifty_time": nifty.get("time"),
        "atm_ce_symbol": contract_symbol("CE"),
        "atm_ce_signal": ce.get("signal_type"),
        "atm_ce_price": ce.get("price"),
        "atm_ce_time": ce.get("time"),
        "atm_pe_symbol": contract_symbol("PE"),
        "atm_pe_signal": pe.get("signal_type"),
        "atm_pe_price": pe.get("price"),
        "atm_pe_time": pe.get("time"),
    }


def _strict_setup(signals: dict[str, dict[str, Any]]) -> tuple[str | None, str]:
    """Require all three exact directional conditions; no 2-of-3 majority."""
    index, ce, pe = (signals.get(k) or {} for k in ("INDEX", "CE", "PE"))
    if not all(x.get("eligible") is True for x in (index, ce, pe)):
        return None, "INSUFFICIENT_FRESH_CONFIRMATIONS"
    kinds = (index.get("signal_type"), ce.get("signal_type"), pe.get("signal_type"))
    if kinds == ("BULLISH", "BULLISH", "BEARISH"):
        return "CE", "TRIPLE_CONFIRMATION_CE"
    if kinds == ("BEARISH", "BEARISH", "BULLISH"):
        return "PE", "TRIPLE_CONFIRMATION_PE"
    return None, "DIRECTIONAL_CONFIRMATIONS_DO_NOT_MATCH"


def _previous_day_summary(candles: list[dict[str, Any]], trade_date: date) -> dict[str, Any]:
    grouped: dict[date, list[dict[str, Any]]] = {}
    for candle in candles:
        stamp = _parse_dt(candle.get("timestamp"))
        if stamp and stamp.date() < trade_date:
            grouped.setdefault(stamp.date(), []).append(candle)
    if not grouped:
        return {"available": False, "reason": "NO_PREVIOUS_TRADING_DAY_CANDLES"}
    previous_date = max(grouped)
    rows = grouped[previous_date]
    high = max(float(x["high"]) for x in rows)
    low = min(float(x["low"]) for x in rows)
    return {
        "available": True,
        "date": previous_date.isoformat(),
        "high": high,
        "low": low,
        "midpoint": (high + low) / 2.0,
        "candle_count": len(rows),
    }


def _target_reached(
    side: str,
    entry_after: datetime | None,
    index_candles: list[dict[str, Any]],
    option_candles: list[dict[str, Any]],
    index_target: float | None,
    option_target: float | None,
) -> tuple[bool, str | None]:
    if entry_after is None:
        return False, None
    if index_target is not None:
        for candle in index_candles:
            stamp = _parse_dt(candle.get("timestamp"))
            if not stamp or stamp < entry_after:
                continue
            if (side == "CE" and float(candle["high"]) >= index_target) or (
                side == "PE" and float(candle["low"]) <= index_target
            ):
                return True, "NIFTY"
    if option_target is not None:
        for candle in option_candles:
            stamp = _parse_dt(candle.get("timestamp"))
            if not stamp or stamp < entry_after:
                continue
            if float(candle["high"]) >= option_target:
                return True, "ATM_" + side
    return False, None


def _market_close(expiry: Any, trade_date: date) -> tuple[time, str]:
    expiry_date = None
    if isinstance(expiry, str):
        try:
            expiry_date = date.fromisoformat(expiry[:10])
        except ValueError:
            expiry_date = None
    effective = date.fromisoformat(LATE_SESSION_OPTIONS_TIMINGS_EFFECTIVE_DATE)
    if trade_date < effective:
        return _as_time(LATE_SESSION_OPTIONS_PREVIOUS_CLOSE, "previous market close"), "PREVIOUS_SCHEDULE"
    if expiry_date == trade_date:
        return _as_time(LATE_SESSION_OPTIONS_EXPIRY_CLOSE, "expiry market close"), "EXPIRY_DAY_CUTOFF"
    return _as_time(LATE_SESSION_OPTIONS_NORMAL_CLOSE, "normal market close"), "NORMAL_DERIVATIVES_CUTOFF"


def _format_price(value: Any, prefix: str = "") -> str:
    if value is None:
        return "—"
    try:
        return f"{prefix}{float(value):,.2f}"
    except (TypeError, ValueError):
        return escape(str(value))


def _telegram_message(now: datetime, result: dict[str, Any]) -> str:
    def safe(value: Any) -> str:
        return escape(str(value if value not in (None, "") else "—"))

    signals = result.get("signals") or {}
    targets = result.get("targets") or {}
    decision = result.get("decision") or {}
    snapshot = result.get("snapshot") or {}
    latest_prices = result.get("latest_prices") or {}
    side = decision.get("side")
    entry_signal = signals.get(side) if side in {"CE", "PE"} else {}
    entry_signal = entry_signal if isinstance(entry_signal, dict) else {}
    lines = [
        "🧭 <b>LATE-SESSION OPTIONS STRATEGY REPORT</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📅 <b>Date:</b> {now.date().isoformat()}",
        f"⏱ <b>Evaluation:</b> {now.strftime('%H:%M:%S')} IST",
        f"📍 <b>Strategy status:</b> <b>{safe(result.get('status'))}</b>",
        "",
        "📊 <b>MARKET SNAPSHOT</b>",
        f"Underlying: <b>{safe(snapshot.get('underlying_symbol') or 'NIFTY')}</b>",
        f"Spot: <b>{_format_price(snapshot.get('spot'))}</b>",
        f"ATM strike: <b>{safe(snapshot.get('atm_strike'))}</b>",
        f"Expiry: <b>{safe(snapshot.get('expiry'))}</b>",
        f"Market close: <b>{safe(result.get('market_close'))} IST</b> ({safe(result.get('market_close_rule'))})",
        "",
        "🔎 <b>TRIPLE CONFIRMATION</b>",
    ]
    for key, label in (("INDEX", "NIFTY"), ("CE", "ATM CE"), ("PE", "ATM PE")):
        signal = signals.get(key) or {}
        icon = "🟢" if signal.get("signal_type") == "BULLISH" else "🔴" if signal.get("signal_type") == "BEARISH" else "⚪"
        lines.append(
            f"{icon} {label} · {safe(signal.get('signal_type'))} · "
            f"{safe(signal.get('freshness'))} · {safe(signal.get('confirmed_at'))}"
        )
    lines.extend([
        f"Result: <b>{safe(decision.get('rule'))}</b>",
        f"Selected setup: <b>{safe(side or 'NO TRADE')}</b>",
        "",
        "🎯 <b>PREVIOUS-TRADING-DAY MIDPOINT TARGETS</b>",
    ])
    for key, label, prefix in (("INDEX", "NIFTY", ""), ("CE", "ATM CE", "₹"), ("PE", "ATM PE", "₹")):
        target = targets.get(key) or {}
        if target.get("available"):
            lines.append(
                f"{label}: {safe(target.get('date'))} | High {_format_price(target.get('high'), prefix)} | "
                f"Low {_format_price(target.get('low'), prefix)} | Midpoint <b>{_format_price(target.get('midpoint'), prefix)}</b> | "
                f"Current {_format_price(latest_prices.get(key), prefix)}"
            )
        else:
            lines.append(f"{label}: TARGET UNAVAILABLE ({safe(target.get('reason'))})")
    lines.extend([
        "",
        "⚡ <b>ENTRY / TARGET STATUS</b>",
        f"Entry decision: <b>{safe(decision.get('entry_status'))}</b>",
        f"Candidate contract: <b>{safe(decision.get('contract_symbol'))}</b>",
        f"Candidate entry premium: <b>{_format_price(entry_signal.get('price'), '₹')}</b>",
        f"Triple-confirmation completed: <b>{safe(decision.get('entry_confirmation_time'))}</b>",
        f"Signal windows: NIFTY {safe(LATE_SESSION_OPTIONS_INDEX_WINDOW_START)}–{safe(LATE_SESSION_OPTIONS_INDEX_WINDOW_END)} IST | CE/PE {safe(LATE_SESSION_OPTIONS_OPTION_WINDOW_START)}–{safe(LATE_SESSION_OPTIONS_OPTION_WINDOW_END)} IST",
        f"Target status: <b>{safe(decision.get('target_status'))}</b>",
        f"Target triggered by: <b>{safe(decision.get('target_trigger') or '—')}</b>",
        "",
        "📦 <b>POSITION / NEXT-DAY RULE</b>",
        "Position status: <b>NOT_TRACKED</b> (this report does not read broker positions or place orders)",
        "If a PE position is actually open overnight: exit PE after the 09:15–09:16 candle closes; then identify the new ATM CE and evaluate the configured CE buy action.",
        "Next-day action time: <b>09:16 IST</b>",
        "",
        "ℹ️ This is a strategy evaluation report only. It does not confirm an order, fill, open position or exit.",
        "━━━━━━━━━━━━━━━━━━━━",
        f"Environment: <b>{'SANDBOX' if UPSTOX_SANDBOX else 'LIVE'} · REPORT ONLY</b>",
    ])
    return "\n".join(lines)


def run_late_session_options_report(
    *,
    now: datetime | None = None,
    payload: dict[str, Any] | None = None,
    collection: Any | None = None,
    candle_fetcher=fetch_merged_one_minute_candles,
) -> dict[str, Any]:
    """Evaluate and send one independent late-session report per trading date."""
    if not LATE_SESSION_OPTIONS_REPORT_ENABLED:
        return {"status": "DISABLED", "reason": "LATE_SESSION_OPTIONS_REPORT_ENABLED=false"}

    local_now = _local_now(now)
    trade_date = local_now.date()
    try:
        target_collection = collection if collection is not None else get_late_session_options_collection()
        market_payload = payload or get_index_ce_pe_supertrend(
            INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY,
            now=local_now,
            include_signal_history=True,
        )
        if not isinstance(market_payload, dict) or market_payload.get("status") != "SUCCESS":
            raise RuntimeError("Index Supertrend service did not return status=SUCCESS.")

        signals = _collect_signals(market_payload, local_now)
        side, rule = _strict_setup(signals)
        underlying = market_payload.get("underlying") or {}
        contracts = market_payload.get("contracts") or {}
        analysis = _build_analysis_object(signals, underlying, contracts)
        selected_leg = contracts.get(side) if side else {}
        selected_leg = selected_leg if isinstance(selected_leg, dict) else {}
        contract = selected_leg.get("contract") if isinstance(selected_leg.get("contract"), dict) else {}
        expiry = market_payload.get("expiry_used")
        close_time, close_rule = _market_close(expiry, trade_date)

        def contract_key(option_side: str) -> str | None:
            leg = contracts.get(option_side) if isinstance(contracts.get(option_side), dict) else {}
            metadata = leg.get("contract") if isinstance(leg.get("contract"), dict) else {}
            return metadata.get("instrument_key")

        keys = {
            "INDEX": underlying.get("instrument_key") or INDEX_SIGNAL_AUTO_TRADE_UNDERLYING_KEY,
            "CE": contract_key("CE"),
            "PE": contract_key("PE"),
        }
        candle_data: dict[str, dict[str, Any]] = {}
        candle_errors: dict[str, str] = {}
        for name, instrument_key in keys.items():
            if not instrument_key:
                candle_errors[name] = "INSTRUMENT_KEY_UNAVAILABLE"
                continue
            try:
                candle_data[name] = candle_fetcher(instrument_key, lookback_days=11, now=local_now)
            except Exception as exc:
                candle_errors[name] = type(exc).__name__
                logger.exception(
                    "Late-session candle retrieval failed | date=%s | instrument=%s",
                    trade_date.isoformat(), name,
                )

        candles = {
            name: (data.get("confirmed_candles") or [])
            for name, data in candle_data.items()
        }
        targets = {
            name: _previous_day_summary(candles.get(name, []), trade_date)
            if name in candles else {"available": False, "reason": candle_errors.get(name, "CANDLE_DATA_UNAVAILABLE")}
            for name in ("INDEX", "CE", "PE")
        }
        latest_prices = {
            name: (rows[-1].get("close") if rows else None)
            for name, rows in candles.items()
        }
        confirmation_times = [
            _parse_dt((signals.get(name) or {}).get("confirmed_at"))
            for name in ("INDEX", "CE", "PE")
        ]
        entry_after = max((x for x in confirmation_times if x is not None), default=None)
        target_trigger = None
        target_reached = False
        target_key = "CE" if side == "CE" else "PE" if side == "PE" else None
        index_target = targets["INDEX"].get("midpoint") if targets["INDEX"].get("available") else None
        option_target = targets[target_key].get("midpoint") if target_key and targets[target_key].get("available") else None
        if side and (index_target is not None or option_target is not None):
            target_reached, target_trigger = _target_reached(
                side, entry_after, candles.get("INDEX", []), candles.get(target_key, []),
                index_target, option_target,
            )

        signal_confirmed_at = entry_after
        signal_before_close = (
            signal_confirmed_at is not None
            and signal_confirmed_at.time().replace(tzinfo=None) <= close_time
        )
        market_open_at_report = local_now.time().replace(tzinfo=None) <= close_time
        if side is None:
            entry_status = "NO_ENTRY_INCOMPLETE_OR_MISMATCHED_CONFIRMATION"
            status = "NO_TRADE"
        elif not signal_before_close:
            entry_status = "SIGNAL_CONFIRMED_AFTER_CONTRACT_CLOSE"
            status = "CONTRACT_CLOSED"
        elif not market_open_at_report:
            entry_status = "CONTRACT_CLOSED_AT_REPORT_TIME"
            status = "CONTRACT_CLOSED"
        else:
            entry_status = "ENTRY_CANDIDATE_CONFIRMED_REPORT_ONLY"
            status = f"{side}_SETUP_CONFIRMED"
        available_target_count = sum(
            1 for target in (targets["INDEX"], targets[target_key] if target_key else {})
            if target.get("available")
        )
        target_status = (
            "NOT_APPLICABLE" if side is None else
            "TARGET_REACHED" if target_reached else
            "NOT_REACHED" if available_target_count == 2 else
            "NOT_REACHED_PARTIAL_DATA" if available_target_count == 1 else
            "TARGET_DATA_UNAVAILABLE"
        )
        if target_reached:
            entry_status = "TARGET_ALREADY_REACHED_BEFORE_REPORT"
        decision = {
            "side": side,
            "rule": rule,
            "entry_status": entry_status,
            "target_status": target_status,
            "target_trigger": target_trigger,
            "contract_symbol": contract.get("trading_symbol") or contract.get("instrument_key"),
            "entry_confirmation_time": signal_confirmed_at.isoformat(timespec="seconds") if signal_confirmed_at else None,
            "report_only": True,
        }
        result = {
            "status": status,
            "trade_date": trade_date.isoformat(),
            "signals": signals,
            "targets": targets,
            "latest_prices": latest_prices,
            "snapshot": {
                "underlying_symbol": underlying.get("symbol") or "NIFTY",
                "spot": underlying.get("spot_price") or latest_prices.get("INDEX"),
                "atm_strike": underlying.get("normalized_strike"),
                "expiry": expiry,
            },
            "decision": decision,
            "market_close": close_time.isoformat(),
            "market_close_rule": close_rule,
            "candle_errors": candle_errors,
            "environment": "SANDBOX" if UPSTOX_SANDBOX else "LIVE",
        }
        message = _telegram_message(local_now, result)
        result["report_text"] = message
        try:
            target_collection.insert_one({
                "_id": trade_date.isoformat(),
                "report_type": "LATE_SESSION_OPTIONS_STRATEGY_REPORT",
                "analysis": analysis,
                "created_at": local_now,
                "result": result,
            })
        except DuplicateKeyError:
            logger.warning("Late-session report already exists; duplicate notification suppressed | date=%s", trade_date)
            return {"status": "ALREADY_REPORTED", "trade_date": trade_date.isoformat()}
        except Exception:
            logger.exception("Late-session report persistence failed | date=%s; notification will still be attempted", trade_date)

        try:
            delivered = send_telegram_message(message, parse_mode="HTML")
            if delivered:
                logger.info("Late-session Telegram report delivered | date=%s | status=%s", trade_date, status)
            else:
                logger.warning("Late-session Telegram report not delivered | date=%s | status=%s", trade_date, status)
        except Exception:
            logger.exception("Late-session Telegram notification raised unexpectedly | date=%s", trade_date)
        logger.info(
            "Late-session strategy report completed | date=%s | status=%s | side=%s | rule=%s",
            trade_date, status, side, rule,
        )
        return result
    except Exception as exc:
        logger.exception("Late-session strategy evaluation failed | date=%s", trade_date.isoformat())
        failure = {
            "status": "FAILED",
            "trade_date": trade_date.isoformat(),
            "error": {"type": type(exc).__name__, "message": str(exc)[:500]},
            "environment": "SANDBOX" if UPSTOX_SANDBOX else "LIVE",
        }
        try:
            failure_message = _telegram_message(local_now, failure)
            send_telegram_message(failure_message, parse_mode="HTML")
        except Exception:
            logger.exception("Late-session failure notification also failed | date=%s", trade_date.isoformat())
        return failure
