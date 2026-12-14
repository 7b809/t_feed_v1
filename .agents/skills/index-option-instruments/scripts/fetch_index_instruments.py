"""List valid index and option instruments around the live underlying spot."""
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


def parse_expiry(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def select_nearest_expiry(contracts: list[dict[str, Any]], today: date | None = None) -> str:
    """Return the earliest non-expired contract expiry in the supplied set."""
    today = today or datetime.now(IST).date()
    expiries = {
        expiry.isoformat()
        for item in contracts
        if (expiry := parse_expiry(item.get("expiry"))) is not None and expiry >= today
    }
    if not expiries:
        raise ValueError("Upstox returned no contracts with a valid future expiry.")
    return min(expiries)


def _request_json(path: str, token: str, params: dict[str, str]) -> dict[str, Any]:
    response = requests.get(
        f"{API_BASE}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Api-Version": "2.0",
        },
        params=params,
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"Unexpected Upstox response type for {path}.")
    if payload.get("status") == "error":
        errors = payload.get("errors") or []
        message = "; ".join(
            str(item.get("message") or item) if isinstance(item, dict) else str(item)
            for item in errors
        )
        raise RuntimeError(message or f"Upstox API returned an error for {path}.")
    return payload


def fetch_spot_ltp(instrument_key: str, token: str) -> float:
    payload = _request_json(
        "/v3/market-quote/ltp", token, {"instrument_key": instrument_key}
    )
    data = payload.get("data")
    if not isinstance(data, dict) or not data:
        raise ValueError("Upstox LTP response did not contain quote data.")
    quote = data.get(instrument_key)
    if not isinstance(quote, dict):
        # The endpoint returns a single requested instrument; tolerate key normalization.
        quote = next((item for item in data.values() if isinstance(item, dict)), None)
    if not isinstance(quote, dict):
        raise ValueError("Could not locate the requested underlying quote in the LTP response.")
    try:
        ltp = float(quote["last_price"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("Underlying LTP is missing or invalid in the Upstox response.") from None
    if ltp <= 0:
        raise ValueError("Underlying LTP must be positive.")
    return ltp


def fetch_option_contracts(
    instrument_key: str, token: str, expiry_selector: str | None
) -> list[dict[str, Any]]:
    params = {"instrument_key": instrument_key}
    if expiry_selector and expiry_selector.casefold() != "nearest":
        params["expiry_date"] = expiry_selector
    payload = _request_json("/v2/option/contract", token, params)
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("Upstox option-contract response did not contain a contract array.")
    return [item for item in data if isinstance(item, dict)]


def resolve_expiry(
    contracts: list[dict[str, Any]], selector: str | None, today: date | None = None
) -> str:
    today = today or datetime.now(IST).date()
    if selector and selector.casefold() not in {"nearest"}:
        # An explicit date must match exactly. API aliases are resolved to the
        # earliest future expiry in the returned family.
        requested_date = parse_expiry(selector)
        if requested_date is not None:
            matching = [
                parse_expiry(item.get("expiry"))
                for item in contracts
                if parse_expiry(item.get("expiry")) == requested_date
            ]
            if not matching or requested_date < today:
                raise ValueError(f"No valid contracts returned for expiry {selector}.")
            return requested_date.isoformat()
    return select_nearest_expiry(contracts, today=today)


def filter_contracts(
    contracts: list[dict[str, Any]],
    underlying_key: str,
    expiry: str,
    lower_strike: float,
    upper_strike: float,
) -> list[dict[str, Any]]:
    selected: dict[str, dict[str, Any]] = {}
    for item in contracts:
        if item.get("underlying_key") != underlying_key:
            continue
        if parse_expiry(item.get("expiry")) != date.fromisoformat(expiry):
            continue
        option_type = str(item.get("instrument_type", "")).upper()
        if option_type not in {"CE", "PE"}:
            continue
        instrument_key = item.get("instrument_key")
        trading_symbol = item.get("trading_symbol")
        try:
            strike = float(item.get("strike_price"))
        except (TypeError, ValueError):
            continue
        if not instrument_key or not trading_symbol:
            continue
        if not lower_strike <= strike <= upper_strike:
            continue
        key = str(instrument_key)
        selected[key] = {
            "instrument_key": key,
            "trading_symbol": str(trading_symbol),
            "_strike": strike,
            "_type_order": 0 if option_type == "CE" else 1,
        }
    return sorted(
        selected.values(),
        key=lambda row: (row["_strike"], row["_type_order"], row["instrument_key"]),
    )


def build_instrument_list(
    index_name: str,
    config: dict[str, Any],
    spot: float,
    contracts: list[dict[str, Any]],
    expiry_selector: str | None,
    range_points: float,
    today: date | None = None,
) -> list[dict[str, str]]:
    expiry = resolve_expiry(contracts, expiry_selector, today=today)
    lower = spot - range_points
    upper = spot + range_points
    options = filter_contracts(
        contracts, config["instrument_key"], expiry, lower, upper
    )
    result = [
        {"instrument_key": item["instrument_key"], "trading_symbol": item["trading_symbol"]}
        for item in options
    ]
    result.append({
        "instrument_key": config["instrument_key"],
        "trading_symbol": config["trading_symbol"],
    })
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Return valid index and CE/PE option instrument identifiers around live spot."
    )
    parser.add_argument("--index", required=True, help="Index name: NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY or SENSEX.")
    parser.add_argument("--expiry", default=None, help="nearest (default), an Upstox expiry alias, or YYYY-MM-DD.")
    parser.add_argument("--range", dest="range_points", type=float, default=None, help="Spot range in points; overrides configured default.")
    args = parser.parse_args()

    try:
        config_map = load_index_config()
        requested_index = args.index.strip()
        index_name = requested_index.upper()
        if index_name in config_map:
            config = config_map[index_name]
        else:
            matched = next(
                ((name, item) for name, item in config_map.items()
                 if str(item.get("instrument_key", "")).casefold() == requested_index.casefold()),
                None,
            )
            if matched is None:
                raise ValueError(
                    f"Unsupported index '{requested_index}'. Use a configured index name "
                    f"or instrument key: {', '.join(sorted(config_map))}."
                )
            index_name, config = matched
        range_points = args.range_points if args.range_points is not None else float(config["range_points"])
        if range_points <= 0:
            raise ValueError("--range must be greater than zero.")
        expiry_selector = (args.expiry or "nearest").strip()
        if expiry_selector.casefold() not in {
            "nearest", "current_week", "next_week", "far_week",
            "current_month", "next_month", "far_month",
        } and parse_expiry(expiry_selector) is None:
            raise ValueError("--expiry must be nearest, a supported Upstox expiry alias, or YYYY-MM-DD.")

        token = os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
        if not token:
            raise RuntimeError("UPSTOX_ACCESS_TOKEN was not provided by the AlgoAI token manager.")
        spot = fetch_spot_ltp(config["instrument_key"], token)
        contracts = fetch_option_contracts(
            config["instrument_key"], token, expiry_selector
        )
        result = build_instrument_list(
            index_name, config, spot, contracts, expiry_selector, range_points
        )
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
        return 0
    except (requests.exceptions.RequestException, RuntimeError, ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        print("[]")
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
