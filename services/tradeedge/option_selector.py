"""Deterministic NIFTY first-candle strike and CE/PE contract selection."""
from __future__ import annotations

import math
from typing import Any, Callable

from services.normalization import normalize_underlying


class OptionSelectionError(RuntimeError):
    pass


def normalize_to_nearest_strike(value: float, step: int = 50) -> int:
    """Round positive index averages to the nearest strike interval (half-up)."""
    number = float(value)
    interval = int(step)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("first-candle average must be a finite positive number")
    if interval <= 0:
        raise ValueError("strike step must be positive")
    return int(math.floor(number / interval + 0.5) * interval)


def resolve_option_pair(first_candle_average: float, search_fn: Callable[..., dict[str, Any]]) -> dict[str, Any]:
    strike = normalize_to_nearest_strike(first_candle_average, 50)
    resolved = {}
    for side in ("CE", "PE"):
        query = f"NIFTY {strike} {side}"
        response = search_fn(query, limit=50)
        results = response.get("results") or []
        if not results:
            raise OptionSelectionError(f"No registered NIFTY {strike} {side} contract found")
        first = dict(results[0])
        try:
            actual_strike = int(float(first.get("strike")))
        except (TypeError, ValueError):
            raise OptionSelectionError(f"First {side} search result has invalid strike metadata")
        actual_underlying = normalize_underlying(first.get("underlying"))
        if (
            actual_strike != strike
            or str(first.get("type") or "").upper() != side
            or actual_underlying not in {"NIFTY", "NIFTY 50"}
        ):
            raise OptionSelectionError(
                f"First {side} search result did not match requested NIFTY {strike} {side}"
            )
        if not str(first.get("instrument_key") or "").strip():
            raise OptionSelectionError(f"First {side} search result has no instrument_key")
        if not str(first.get("expiry") or "").strip():
            raise OptionSelectionError(f"First {side} search result has no expiry metadata")
        resolved[side.lower()] = {
            "instrument_key": first["instrument_key"],
            "trading_symbol": first.get("trading_symbol") or first["instrument_key"],
            "underlying": first.get("underlying") or "NIFTY",
            "strike_price": strike,
            "strike": strike,
            "strike_type": side,
            "type": side,
            "expiry": str(first["expiry"]),
            "is_index": False,
        }
    if resolved["ce"]["expiry"] != resolved["pe"]["expiry"]:
        raise OptionSelectionError(
            f"CE/PE first search results have different expiries: "
            f"{resolved['ce']['expiry']} vs {resolved['pe']['expiry']}"
        )
    return {
        "strike": strike,
        "expiry": resolved["ce"]["expiry"],
        "ce": resolved["ce"],
        "pe": resolved["pe"],
    }
