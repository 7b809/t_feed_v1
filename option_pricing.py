"""Indicative option-premium projection using the latest option-chain Greeks.

This is a local delta-gamma approximation, not a full volatility-surface repricing
model. It deliberately reports an unavailable projection when essential inputs
are missing or the resulting premium is not economically valid.
"""
import math


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def project_option_premium(
    option: dict,
    underlying_move: float,
    horizon_minutes: float,
) -> dict:
    """Estimate a future premium from LTP + Delta/Gamma + optional Theta decay."""
    current_ltp = _finite_number(option.get("ltp"))
    delta = _finite_number(option.get("delta"))
    gamma = _finite_number(option.get("gamma"))
    theta = _finite_number(option.get("theta"))
    move = _finite_number(underlying_move)
    horizon = _finite_number(horizon_minutes)

    missing = []
    if current_ltp is None or current_ltp <= 0:
        missing.append("valid current option LTP")
    if delta is None:
        missing.append("Delta")
    if gamma is None:
        missing.append("Gamma")
    if move is None:
        missing.append("underlying price move")
    if horizon is None or horizon < 0:
        missing.append("valid projection horizon")

    if missing:
        return {
            "projection_status": "unavailable",
            "projected_ltp": None,
            "premium_change": None,
            "premium_change_pct": None,
            "projection_method": "delta_gamma_approximation",
            "projection_reason": "Missing required inputs: " + ", ".join(missing),
            "projection_assumptions": [
                "A projection is not shown when current LTP, Delta or Gamma is unavailable."
            ],
        }

    delta_effect = delta * move
    gamma_effect = 0.5 * gamma * move * move
    theta_effect = theta * (horizon / 1440.0) if theta is not None else 0.0
    projected = current_ltp + delta_effect + gamma_effect + theta_effect

    if not math.isfinite(projected) or projected <= 0:
        return {
            "projection_status": "unavailable",
            "projected_ltp": None,
            "premium_change": None,
            "premium_change_pct": None,
            "projection_method": "delta_gamma_approximation",
            "projection_reason": (
                "The Greek-based estimate produced a zero, negative or invalid premium; "
                "no projected price is shown."
            ),
            "projection_assumptions": [
                "The projection is suppressed rather than forcing an invalid option premium."
            ],
        }

    change = projected - current_ltp
    assumptions = [
        "Indicative Delta-Gamma approximation using the latest option-chain Greeks.",
        "Implied volatility is held unchanged; no volatility shock is modeled.",
        "Bid-ask spread, slippage, brokerage, taxes and market impact are excluded.",
        "The estimate is not a live quote or a guaranteed execution price.",
    ]
    if theta is not None:
        assumptions.append(
            "Theta is applied pro-rata over the configured projection horizon, treating Theta as a per-day value."
        )
    else:
        assumptions.append("Theta adjustment is omitted because the Theta value is unavailable.")

    return {
        "projection_status": "estimated",
        "projected_ltp": round(projected, 2),
        "premium_change": round(change, 2),
        "premium_change_pct": round((change / current_ltp) * 100.0, 2),
        "projection_method": "delta_gamma_approximation",
        "projection_reason": None,
        "projection_assumptions": assumptions,
        "projection_components": {
            "delta_effect": round(delta_effect, 4),
            "gamma_effect": round(gamma_effect, 4),
            "theta_effect": round(theta_effect, 4),
            "horizon_minutes": horizon,
        },
    }
