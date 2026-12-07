"""Backfill the top-level analysis object in existing report documents.

Run from the repository root:
    python scripts/backfill_report_analysis.py
    python scripts/backfill_report_analysis.py --apply
    python scripts/backfill_report_analysis.py --apply --date 2026-12-07

The script uses the existing .env/MongoDB configuration and collection names.
It never replaces a report document: only the top-level analysis field is
updated. Missing historical option symbols remain null unless reliable full
trading-symbol metadata is available in that document or its same-date daily
Supertrend report.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import (  # noqa: E402
    get_daily_supertrend_signal_report_collection,
    get_late_session_options_collection,
)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _full_trading_symbol(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    symbol = value.strip()
    if not symbol or "|" in symbol or symbol.upper() in {"CE", "PE"}:
        return None
    return symbol


def _signal_values(signal: Any) -> tuple[Any, Any, Any]:
    row = _dict(signal)
    raw = _dict(row.get("raw"))
    return (
        row.get("signal_type"),
        row.get("price"),
        row.get("signal_time") or row.get("time") or raw.get("time"),
    )


def _contract_symbol(contracts: Any, side: str) -> str | None:
    leg = _dict(_dict(contracts).get(side))
    metadata = _dict(leg.get("contract"))
    return _full_trading_symbol(metadata.get("trading_symbol"))


def build_daily_analysis(document: dict[str, Any]) -> dict[str, Any]:
    snapshot = _dict(document.get("market_snapshot"))
    signals = _dict(document.get("signals"))
    nifty = _dict(signals.get("nifty"))
    ce = _dict(signals.get("atm_ce"))
    pe = _dict(signals.get("atm_pe"))
    nifty_signal, nifty_price, nifty_time = _signal_values(nifty)
    ce_signal, ce_price, ce_time = _signal_values(ce)
    pe_signal, pe_price, pe_time = _signal_values(pe)
    return {
        "nifty_symbol": snapshot.get("underlying") or nifty.get("instrument") or "NIFTY",
        "nifty_signal": nifty_signal,
        "nifty_price": nifty_price,
        "nifty_time": nifty_time,
        "atm_ce_symbol": _contract_symbol(snapshot.get("contracts"), "CE"),
        "atm_ce_signal": ce_signal,
        "atm_ce_price": ce_price,
        "atm_ce_time": ce_time,
        "atm_pe_symbol": _contract_symbol(snapshot.get("contracts"), "PE"),
        "atm_pe_signal": pe_signal,
        "atm_pe_price": pe_price,
        "atm_pe_time": pe_time,
    }


def _same_contract_metadata(late_snapshot: dict[str, Any], daily_snapshot: dict[str, Any]) -> bool:
    """Only reuse daily symbols when both strike and expiry match the late report."""
    late_strike = late_snapshot.get("atm_strike")
    daily_contracts = _dict(daily_snapshot.get("contracts"))
    metadata_rows = [
        _dict(_dict(daily_contracts.get(side)).get("contract"))
        for side in ("CE", "PE")
    ]
    late_expiry = str(late_snapshot.get("expiry") or "")[:10]
    if late_strike is None or not late_expiry:
        return False
    try:
        expected_strike = float(late_strike)
    except (TypeError, ValueError):
        return False
    for metadata in metadata_rows:
        try:
            strike_matches = float(metadata.get("strike_price")) == expected_strike
        except (TypeError, ValueError):
            strike_matches = False
        expiry_matches = str(metadata.get("expiry") or "")[:10] == late_expiry
        if strike_matches and expiry_matches:
            return True
    return False


def build_late_analysis(
    document: dict[str, Any],
    same_date_daily_document: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = _dict(document.get("result"))
    signals = _dict(result.get("signals"))
    snapshot = _dict(result.get("snapshot"))
    decision = _dict(result.get("decision"))
    daily_snapshot = _dict(_dict(same_date_daily_document).get("market_snapshot"))
    daily_contracts = _dict(daily_snapshot.get("contracts"))
    can_reuse_daily_metadata = bool(
        same_date_daily_document
        and _same_contract_metadata(snapshot, daily_snapshot)
    )

    ce_symbol = None
    pe_symbol = None
    selected_side = str(decision.get("side") or "").upper()
    selected_symbol = _full_trading_symbol(decision.get("contract_symbol"))
    if selected_side == "CE":
        ce_symbol = selected_symbol
    elif selected_side == "PE":
        pe_symbol = selected_symbol

    if can_reuse_daily_metadata:
        ce_symbol = ce_symbol or _contract_symbol(daily_contracts, "CE")
        pe_symbol = pe_symbol or _contract_symbol(daily_contracts, "PE")

    nifty = _dict(signals.get("INDEX"))
    ce = _dict(signals.get("CE"))
    pe = _dict(signals.get("PE"))
    nifty_signal, nifty_price, nifty_time = _signal_values(nifty)
    ce_signal, ce_price, ce_time = _signal_values(ce)
    pe_signal, pe_price, pe_time = _signal_values(pe)
    return {
        "nifty_symbol": snapshot.get("underlying_symbol") or "NIFTY",
        "nifty_signal": nifty_signal,
        "nifty_price": nifty_price,
        "nifty_time": nifty_time,
        "atm_ce_symbol": ce_symbol,
        "atm_ce_signal": ce_signal,
        "atm_ce_price": ce_price,
        "atm_ce_time": ce_time,
        "atm_pe_symbol": pe_symbol,
        "atm_pe_signal": pe_signal,
        "atm_pe_price": pe_price,
        "atm_pe_time": pe_time,
    }


def backfill(*, apply: bool = False, only_date: str | None = None,
             force: bool = False) -> dict[str, Any]:
    daily_collection = get_daily_supertrend_signal_report_collection()
    late_collection = get_late_session_options_collection()

    date_filter = {"_id": only_date} if only_date else {}
    daily_documents = list(daily_collection.find(date_filter))
    daily_by_date = {str(row.get("_id")): row for row in daily_documents}

    summary: dict[str, Any] = {
        "mode": "APPLY" if apply else "DRY_RUN",
        "daily_supertrend": {"scanned": 0, "would_update": 0, "updated": 0},
        "late_session": {"scanned": 0, "would_update": 0, "updated": 0,
                         "missing_full_ce_symbol": 0, "missing_full_pe_symbol": 0},
    }

    def process(collection: Any, document: dict[str, Any], analysis: dict[str, Any],
                section: str) -> None:
        stats = summary[section]
        stats["scanned"] += 1
        if not force and isinstance(document.get("analysis"), dict):
            return
        stats["would_update"] += 1
        if section == "late_session":
            if not analysis.get("atm_ce_symbol"):
                stats["missing_full_ce_symbol"] += 1
            if not analysis.get("atm_pe_symbol"):
                stats["missing_full_pe_symbol"] += 1
        if apply:
            collection.update_one(
                {"_id": document["_id"]},
                {"$set": {"analysis": analysis}},
                upsert=False,
            )
            stats["updated"] += 1

    for document in daily_documents:
        process(daily_collection, document, build_daily_analysis(document), "daily_supertrend")

    late_documents = list(late_collection.find(date_filter))
    for document in late_documents:
        same_date = daily_by_date.get(str(document.get("_id")))
        process(
            late_collection,
            document,
            build_late_analysis(document, same_date),
            "late_session",
        )

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="Write analysis fields. Without this flag, run a dry run.")
    parser.add_argument("--date", help="Restrict backfill to YYYY-MM-DD.")
    parser.add_argument("--force", action="store_true",
                        help="Rebuild analysis even when a document already has one.")
    args = parser.parse_args()
    if args.date:
        from datetime import date
        date.fromisoformat(args.date)
    summary = backfill(apply=args.apply, only_date=args.date, force=args.force)
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
