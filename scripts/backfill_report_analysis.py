"""Backfill the top-level analysis object in existing Daily Supertrend report documents.

Run from the repository root:
    python scripts/backfill_report_analysis.py
    python scripts/backfill_report_analysis.py --apply
    python scripts/backfill_report_analysis.py --apply --date 2026-12-07

The script uses the existing .env/MongoDB configuration and collection names.
It never replaces a report document: only the top-level analysis field is
updated. Option symbols are read from the report's own market snapshot metadata.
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


def backfill(*, apply: bool = False, only_date: str | None = None,
             force: bool = False) -> dict[str, Any]:
    collection = get_daily_supertrend_signal_report_collection()
    date_filter = {"_id": only_date} if only_date else {}
    documents = list(collection.find(date_filter))

    summary: dict[str, Any] = {
        "mode": "APPLY" if apply else "DRY_RUN",
        "daily_supertrend": {"scanned": 0, "would_update": 0, "updated": 0},
    }
    stats = summary["daily_supertrend"]
    for document in documents:
        stats["scanned"] += 1
        if not force and isinstance(document.get("analysis"), dict):
            continue
        stats["would_update"] += 1
        if apply:
            collection.update_one(
                {"_id": document["_id"]},
                {"$set": {"analysis": build_daily_analysis(document)}},
                upsert=False,
            )
            stats["updated"] += 1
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
