"""Indicative option-premium projection with conservative Greek validation.

Upstox documents the meaning of Delta/Gamma/Theta but does not specify Theta's
time unit in the option-chain schema. Theta is therefore deliberately excluded
until its unit is independently confirmed. This is not a full option-pricing
model and must not be treated as a quote or forecast.
"""
import math


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _confidence(score):
    if score >= 5:
        return "high"
    if score >= 3:
        return "medium"
    return "low"


def _spread_quality(option):
    bid = _finite_number(option.get("bid_price"))
    ask = _finite_number(option.get("ask_price"))
    if bid is None or ask is None or bid <= 0 or ask < bid:
        return False
    mid = (bid + ask) / 2.0
    if mid <= 0:
        return False
    return ((ask - bid) / mid) * 100.0 <= 10.0


def _score_projection(option, current_ltp, delta, gamma, iv, delta_effect,
                      gamma_effect, change_pct, projected):
    """Return a transparent 0-6 score based on observable input/model checks."""
    checks = [
        current_ltp is not None and current_ltp > 0,
        delta is not None and -1.0 <= delta <= 1.0,
        gamma is not None and 0.0 <= gamma <= 0.1,
        iv is not None and 0.0 < iv <= 5.0,
        _spread_quality(option),
        (
            projected is not None
            and projected > 0
            and change_pct is not None
            and abs(change_pct) <= 50.0
            and abs(gamma_effect) <= max(current_ltp, abs(delta_effect))
        ),
    ]
    return sum(bool(check) for check in checks)


def project_option_premium(
    option: dict,
    underlying_move: float,
    horizon_minutes: float,
) -> dict:
    """Estimate premium using Delta-Gamma only; score input/model quality."""
    current_ltp = _finite_number(option.get("ltp"))
    delta = _finite_number(option.get("delta"))
    gamma = _finite_number(option.get("gamma"))
    iv = _finite_number(option.get("iv"))
    move = _finite_number(underlying_move)
    horizon = _finite_number(horizon_minutes)

    limitations = [
        "Implied volatility is held constant; no volatility shock is modeled.",
        "Delta and Gamma are held constant over the full underlying move.",
        "Theta is excluded because Upstox's option-chain documentation does not specify its time unit.",
        "Bid-ask spread, slippage, brokerage, taxes and market impact are not included in the projected price.",
        "This is an indicative mathematical estimate, not a live quote or guaranteed execution price.",
    ]

    missing = []
    if current_ltp is None or current_ltp <= 0:
        missing.append("valid current option LTP")
    if delta is None or not -1.0 <= delta <= 1.0:
        missing.append("valid Delta in the range -1 to 1")
    if gamma is None or not 0.0 <= gamma <= 0.1:
        missing.append("valid non-negative Gamma (maximum sanity bound 0.1)")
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
            "projection_score": "0/6",
            "projection_confidence": "low",
            "projection_confidence_points": 0,
            "projection_limitations": limitations,
            "projection_reason": "Missing or invalid inputs: " + ", ".join(missing),
            "projection_assumptions": [
                "Theta is not applied; its documented time unit is not sufficiently specified."
            ],
        }

    delta_effect = delta * move
    gamma_effect = 0.5 * gamma * move * move
    projected = current_ltp + delta_effect + gamma_effect

    if not math.isfinite(projected) or projected <= 0:
        return {
            "projection_status": "unavailable",
            "projected_ltp": None,
            "premium_change": None,
            "premium_change_pct": None,
            "projection_method": "delta_gamma_approximation",
            "projection_score": "0/6",
            "projection_confidence": "low",
            "projection_confidence_points": 0,
            "projection_limitations": limitations,
            "projection_reason": (
                "The Delta-Gamma estimate produced a zero, negative or invalid premium; "
                "no projected price is shown."
            ),
            "projection_assumptions": [
                "Theta is excluded because its time unit has not been confirmed."
            ],
        }

    change = projected - current_ltp
    change_pct = (change / current_ltp) * 100.0
    score = _score_projection(
        option, current_ltp, delta, gamma, iv,
        delta_effect, gamma_effect, change_pct, projected,
    )
    score_label = _confidence(score)

    score_details = [
        "1 point: valid positive current option LTP",
        "1 point: Delta is within -1 to +1",
        "1 point: Gamma is within the configured sanity range 0 to 0.1",
        "1 point: valid implied volatility is present (0 < IV <= 5, decimal representation)",
        "1 point: valid two-sided bid/ask quote with spread no wider than 10% of mid",
        "1 point: projected change is within +/-50% and Gamma contribution is not larger than both LTP and Delta contribution",
    ]
    assumptions = [
        "Indicative second-order Taylor approximation: LTP + Delta × move + 0.5 × Gamma × move².",
        "Upstox documents Delta as premium sensitivity to underlying movement and Gamma as the rate of Delta change.",
        "Implied volatility is not repriced and is held constant.",
        "Theta is deliberately excluded until its time unit is confirmed.",
    ]

    return {
        "projection_status": "estimated",
        "projected_ltp": round(projected, 2),
        "premium_change": round(change, 2),
        "premium_change_pct": round(change_pct, 2),
        "projection_method": "delta_gamma_approximation",
        "projection_score": f"{score}/6",
        "projection_confidence": score_label,
        "projection_confidence_points": score,
        "projection_score_details": score_details,
        "projection_limitations": limitations,
        "projection_reason": None,
        "projection_assumptions": assumptions,
        "projection_components": {
            "delta_effect": round(delta_effect, 4),
            "gamma_effect": round(gamma_effect, 4),
            "theta_effect": 0.0,
            "horizon_minutes": horizon,
            "theta_applied": False,
        },
    }
