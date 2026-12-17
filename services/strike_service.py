"""NIFTY strike rounding and CE/PE pair selection."""
import math
import re
from collections import defaultdict

_SYMBOL_RE = re.compile(r"^NIFTY\s+(\d+(?:\.\d+)?)\s+(CE|PE)\s+(.+)$", re.IGNORECASE)

def calculate_target_strike(last_price: float) -> int:
    if last_price <= 0:
        raise ValueError("NIFTY last_price must be positive")
    return int(math.ceil(float(last_price) / 50.0) * 50)

def select_option_instruments(instruments: list[dict], target_strike: int) -> dict:
    """Prefer the nearest complete CE/PE pair with same expiry and strike.
    On equal distance prefer the higher strike. If no pair exists, select the
    nearest available strike/expiry group and retain its available leg(s).
    """
    groups: dict[tuple[int, str], dict] = defaultdict(dict)
    for item in instruments:
        symbol = str(item.get("trading_symbol", "")).strip()
        key = item.get("instrument_key")
        match = _SYMBOL_RE.match(symbol)
        if not match or not key:
            continue
        strike = int(float(match.group(1)))
        side = match.group(2).upper()
        expiry = " ".join(match.group(3).upper().split())
        groups[(strike, expiry)][side] = {"instrument_key": str(key), "trading_symbol": symbol}
    complete = [(strike, expiry, legs) for (strike, expiry), legs in groups.items()
                if "CE" in legs and "PE" in legs]
    candidates = complete or [(strike, expiry, legs) for (strike, expiry), legs in groups.items() if legs]
    if not candidates:
        raise RuntimeError("Completed instrument response contains no parseable NIFTY CE/PE symbols")
    candidates.sort(key=lambda item: (abs(item[0] - target_strike), -item[0], item[1]))
    strike, expiry, legs = candidates[0]
    is_pair = "CE" in legs and "PE" in legs
    if strike == target_strike:
        selection_type = "exact" if is_pair else "exact_available_leg"
    else:
        selection_type = "nearest_pair" if is_pair else "nearest_available_leg"
    return {
        "isolated_strike": strike,
        "expiry": expiry,
        "selection_type": selection_type,
        "instruments": {side: legs[side] for side in ("CE", "PE") if side in legs},
    }
