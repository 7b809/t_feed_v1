"""Immutable daily persistence for NIFTY Supertrend signal reports."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pymongo.errors import DuplicateKeyError

from core.config import get_daily_supertrend_signal_report_collection
from core.logger import get_logger

logger = get_logger(__file__)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def build_analysis_object(
    *,
    signals: dict[str, Any],
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Build the compact analysis block using evaluated signals and contract metadata."""
    underlying = _dict(snapshot.get("underlying"))
    contracts = _dict(snapshot.get("contracts"))

    def signal_values(key: str) -> tuple[Any, Any, Any]:
        signal = _dict(signals.get(key))
        return (
            signal.get("signal_type"),
            signal.get("price"),
            signal.get("time") or signal.get("signal_time"),
        )

    def trading_symbol(side: str) -> str | None:
        leg = _dict(contracts.get(side))
        metadata = _dict(leg.get("contract"))
        value = metadata.get("trading_symbol")
        return str(value).strip() if value not in (None, "") else None

    nifty_signal, nifty_price, nifty_time = signal_values("INDEX")
    ce_signal, ce_price, ce_time = signal_values("CE")
    pe_signal, pe_price, pe_time = signal_values("PE")

    return {
        "nifty_symbol": underlying.get("symbol") or "NIFTY",
        "nifty_signal": nifty_signal,
        "nifty_price": nifty_price,
        "nifty_time": nifty_time,
        "atm_ce_symbol": trading_symbol("CE"),
        "atm_ce_signal": ce_signal,
        "atm_ce_price": ce_price,
        "atm_ce_time": ce_time,
        "atm_pe_symbol": trading_symbol("PE"),
        "atm_pe_signal": pe_signal,
        "atm_pe_price": pe_price,
        "atm_pe_time": pe_time,
    }


def build_daily_report_entity(
    *,
    trade_date: str,
    evaluated_at: datetime,
    outcome: dict[str, Any],
    signals: dict[str, Any],
    snapshot: dict[str, Any],
    decision: dict[str, Any],
    execution: dict[str, Any],
    report_text: str,
    environment: str,
) -> dict[str, Any]:
    """Build the durable, structured daily report document.

    The trading date is the MongoDB _id, so one date can have only one
    canonical report. Raw signal/decision/execution payloads are retained
    alongside compact fields used by dashboards and queries.
    """
    underlying = _dict(snapshot.get("underlying"))
    contracts = _dict(snapshot.get("contracts"))
    vote_summary = _dict(decision.get("vote_summary"))
    vote_counts = _dict(vote_summary.get("vote_counts"))
    vote_rows = {
        str(row.get("instrument")): row
        for row in (vote_summary.get("by_instrument") or [])
        if isinstance(row, dict)
    }

    def signal_entity(key: str) -> dict[str, Any]:
        signal = _dict(signals.get(key))
        return {
            "instrument": signal.get("instrument", key),
            "signal_type": signal.get("signal_type"),
            "freshness": signal.get("freshness", "NO_SIGNAL"),
            "eligible": bool(signal.get("eligible", False)),
            "price": signal.get("price"),
            "signal_time": signal.get("time"),
            "confirmed_at": signal.get("confirmed_at"),
            "reason": signal.get("reason"),
            "raw": signal,
        }

    def vote_entity(key: str) -> dict[str, Any]:
        row = _dict(vote_rows.get(key))
        return {
            "signal_type": row.get("signal_type"),
            "freshness": row.get("freshness", "NO_SIGNAL"),
            "vote": row.get("vote"),
            "counted": bool(row.get("counted", False)),
        }

    windows = _dict(decision.get("signal_windows"))
    index_window = _dict(windows.get("index"))
    option_window = _dict(windows.get("options"))
    selected_side = decision.get("option_type")
    market_snapshot = {
        "underlying": underlying.get("symbol") or "NIFTY",
        "underlying_key": underlying.get("instrument_key"),
        "spot": underlying.get("spot_price"),
        "atm_strike": underlying.get("normalized_strike"),
        "expiry": snapshot.get("expiry_used"),
        "contracts": contracts,
    }

    return {
        "analysis": build_analysis_object(signals=signals, snapshot=snapshot),
        "_id": trade_date,
        "report_type": "DAILY_SUPERTREND_SIGNAL_REPORT",
        "date": trade_date,
        "evaluation": {
            "timestamp": evaluated_at,
            "time": evaluated_at.strftime("%H:%M:%S"),
            "timezone": evaluated_at.tzinfo.key if getattr(evaluated_at.tzinfo, "key", None) else str(evaluated_at.tzinfo),
        },
        "task_status": outcome.get("task_status", "FAILED"),
        "market_snapshot": market_snapshot,
        "signals": {
            "nifty": signal_entity("INDEX"),
            "atm_ce": signal_entity("CE"),
            "atm_pe": signal_entity("PE"),
        },
        "decision": {
            "selected_side": selected_side or "NO TRADE",
            "rule": decision.get("rule") or outcome.get("reason"),
            "fresh_votes": {
                "ce": int(vote_counts.get("CE", 0) or 0),
                "pe": int(vote_counts.get("PE", 0) or 0),
                "total": int(vote_summary.get("total_instruments", 3) or 3),
                "counted": int(vote_summary.get("fresh_vote_count", 0) or 0),
                "required": int(vote_summary.get("required_votes", 2) or 2),
            },
            "votes": {
                "nifty": vote_entity("INDEX"),
                "atm_ce": vote_entity("CE"),
                "atm_pe": vote_entity("PE"),
            },
            "signal_windows": {
                "index": index_window,
                "options": option_window,
                "timezone": windows.get("timezone"),
            },
            "execution_basis": decision.get("execution_basis"),
            "raw": decision,
        },
        "execution": execution or None,
        "environment": environment,
        "reason": outcome.get("reason"),
        "error": outcome.get("error"),
        "step": outcome.get("step"),
        "run_id": outcome.get("run_id"),
        "report_text": report_text,
        "created_at": evaluated_at,
        "schema_version": 1,
    }


def persist_daily_report(
    *,
    trade_date: str,
    evaluated_at: datetime,
    outcome: dict[str, Any],
    signals: dict[str, Any],
    snapshot: dict[str, Any],
    decision: dict[str, Any],
    execution: dict[str, Any],
    report_text: str,
    environment: str,
    collection: Any | None = None,
) -> bool:
    """Insert one immutable report per date; never overwrite an existing one.

    Returns True when inserted, False when the date already exists or
    persistence fails. Failures are logged and do not trigger another order.
    """
    try:
        target = collection if collection is not None else get_daily_supertrend_signal_report_collection()
        entity = build_daily_report_entity(
            trade_date=trade_date,
            evaluated_at=evaluated_at,
            outcome=outcome,
            signals=signals,
            snapshot=snapshot,
            decision=decision,
            execution=execution,
            report_text=report_text,
            environment=environment,
        )
        target.insert_one(entity)
        logger.info(
            "Daily Supertrend report persisted | date=%s | status=%s | collection=%s",
            trade_date,
            outcome.get("task_status"),
            getattr(target, "name", "daily_supertrend_signal_reports"),
        )
        return True
    except DuplicateKeyError:
        logger.warning(
            "Daily Supertrend report already exists; immutable record was not overwritten | date=%s",
            trade_date,
        )
        return False
    except Exception:
        logger.exception(
            "Could not persist Daily Supertrend report | date=%s | status=%s",
            trade_date,
            outcome.get("task_status"),
        )
        return False
