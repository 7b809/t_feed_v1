"""Index-specific ATM strike normalization."""
from __future__ import annotations
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from services.index_registry import resolve_index

def normalize_index_strike(underlying_key: str | None, spot_price: float) -> dict[str, Any]:
    """Round spot to the nearest configured interval using half-up rounding."""
    index = resolve_index(underlying_key)
    try:
        spot = Decimal(str(spot_price))
        step = Decimal(str(index["strike_step"]))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("spot_price and strike_step must be valid numbers.") from None
    if not spot.is_finite() or spot <= 0 or not step.is_finite() or step <= 0:
        raise ValueError("spot_price and strike_step must be finite and positive.")
    strike = (spot / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step
    strike_value: int | float = int(strike) if strike == strike.to_integral_value() else float(strike)
    return {
        "underlying_key": index["underlying_key"],
        "underlying_symbol": index["underlying_symbol"],
        "spot_price": float(spot),
        "strike_step": int(step) if step == step.to_integral_value() else float(step),
        "normalized_strike": strike_value,
        "normalization": "nearest_strike_half_up",
    }
