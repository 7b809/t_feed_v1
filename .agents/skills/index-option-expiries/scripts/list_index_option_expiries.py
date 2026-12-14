"""List all upcoming option expiry dates for a configured index."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

API_BASE = "https://api.upstox.com"
IST = ZoneInfo("Asia/Kolkata")
TIMEOUT = (5, 25)
CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "index_mapping.json"


def load_index_config() -> dict[str, dict[str, Any]]:
    payload = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not payload:
        raise ValueError("Index mapping configuration must be a non-empty JSON object.")
    return payload


def resolve_index(value: str, config_map: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    requested = value.strip()
    name = requested.upper()
    if name in config_map:
        return name, config_map[name]
    match = next(
        ((key, item) for key, item in config_map.items()
         if str(item.get("instrument_key", "")).casefold() == requested.casefold()),
        None,
    )
    if match is None:
        raise ValueError(
            f"Unsupported index '{requested}'. Use one of: {', '.join(sorted(config_map))}."
        )
    return match


def extract_expiry_dates(contracts: list[dict[str, Any]], today: date | None = None) -> list[str]:
    """Return unique, valid expiry dates that have not passed, in ascending order."""
    today = today or datetime.now(IST).date()
    dates: set[date] = set()
    for contract in contracts:
        raw = contract.get("expiry")
        if not isinstance(raw, str):
            continue
        try:
            expiry = date.fromisoformat(raw.strip()[:10])
        except ValueError:
            continue
        if expiry >= today:
            dates.add(expiry)
    return [item.isoformat() for item in sorted(dates)]


def fetch_contracts(instrument_key: str, token: str) -> list[dict[str, Any]]:
    response = requests.get(
        f"{API_BASE}/v2/option/contract",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Api-Version": "2.0",
        },
        params={"instrument_key": instrument_key},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Upstox option-contract response was not a JSON object.")
    if payload.get("status") == "error":
        errors = payload.get("errors") or []
        message = "; ".join(
            str(item.get("message") or item) if isinstance(item, dict) else str(item)
            for item in errors
        )
        raise RuntimeError(message or "Upstox option-contract API returned an error.")
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("Upstox option-contract response did not contain a contract array.")
    return [item for item in data if isinstance(item, dict)]


def main() -> int:
    parser = argparse.ArgumentParser(description="List upcoming option expiry dates for an index.")
    parser.add_argument("--index", required=True, help="Configured index name or Upstox instrument key.")
    args = parser.parse_args()

    try:
        config_map = load_index_config()
        index_name, config = resolve_index(args.index, config_map)
        token = os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
        if not token:
            raise RuntimeError("UPSTOX_ACCESS_TOKEN was not provided by the AlgoAI token manager.")
        contracts = fetch_contracts(config["instrument_key"], token)
        expiries = extract_expiry_dates(contracts)
        if not expiries:
            raise ValueError(f"Upstox returned no upcoming expiry dates for {index_name}.")
        result = {
            "metadata": {
                "index": index_name,
                "underlying_instrument_key": config["instrument_key"],
                "underlying_trading_symbol": config["trading_symbol"],
                "generated_at": datetime.now(IST).isoformat(),
                "total_expiries": len(expiries),
            },
            "expiries": expiries,
            "data_quality": {"status": "complete", "errors": []},
        }
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
        return 0
    except (requests.exceptions.RequestException, RuntimeError, ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({
            "metadata": {},
            "expiries": [],
            "data_quality": {"status": "error", "errors": [str(exc)[:300]]},
        }, indent=2, ensure_ascii=False))
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
