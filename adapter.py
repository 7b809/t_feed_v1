"""Convert raw Upstox option-chain data into watcher snapshots.

This module owns market-change detection and scenario construction. Actual
Upstox HTTP/SDK operations live exclusively in services.option_chain_service.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from config import settings
from core.logger import get_logger
from option_pricing import project_option_premium
from services.option_chain_service import get_filtered_option_chain

IST = ZoneInfo("Asia/Kolkata")
logger = get_logger(__name__)


def fetch_raw_chain(instrument_key: str | None = None) -> dict:
    """Fetch a fresh option-chain payload for the requested index."""
    return get_filtered_option_chain(
        instrument_key=instrument_key or settings.instrument_key,
        strike_range=settings.strike_range,
    )


def _number(value):
    try:
        number = float(value) if value is not None else None
        return number if number is not None and number == number and abs(number) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _side_metrics(row: dict, side_name: str) -> dict:
    side = row.get(side_name) or {}
    market = side.get("market_data") or {}
    greeks = side.get("option_greeks") or {}
    return {
        "instrument_key": side.get("instrument_key"),
        "ltp": _number(market.get("ltp")),
        "oi": _number(market.get("oi")),
        "prev_oi": _number(market.get("prev_oi")),
        "volume": _number(market.get("volume")),
        "bid_price": _number(market.get("bid_price")),
        "ask_price": _number(market.get("ask_price")),
        "iv": _number(greeks.get("iv")),
        "delta": _number(greeks.get("delta")),
        "gamma": _number(greeks.get("gamma")),
        "theta": _number(greeks.get("theta")),
        "vega": _number(greeks.get("vega")),
    }


def _build_scenario(
    chain: list[dict],
    spot: float,
    move: float,
    expiry: str | None,
    index_name: str,
) -> dict:
    """Select the option nearest the scenario level and calculate its premium estimate."""
    target = round(spot + move, 2)
    option_type = "CE" if move >= 0 else "PE"
    side_name = "call" if option_type == "CE" else "put"
    candidates = [
        row for row in chain
        if _number(row.get("strike")) is not None and isinstance(row.get(side_name), dict)
    ]
    selected = min(candidates, key=lambda row: abs(row["strike"] - target)) if candidates else None
    option = (selected or {}).get(side_name) or {}
    projection = project_option_premium(
        option=option,
        underlying_move=move,
        horizon_minutes=settings.horizon_minutes,
    )
    return {
        "index": index_name,
        "if_index_reaches": target,
        "if_nifty_reaches": target,  # Legacy response field retained for existing NIFTY clients.
        "underlying_move_points": move,
        "option_type": option_type,
        "strike": selected.get("strike") if selected else None,
        "expiry": expiry,
        "contract": option.get("instrument_key"),
        "current_ltp": option.get("ltp"),
        "iv": option.get("iv"),
        "delta": option.get("delta"),
        "gamma": option.get("gamma"),
        "theta": option.get("theta"),
        "vega": option.get("vega"),
        **projection,
        "note": (
            f"{option_type} selected at the strike nearest to the {index_name} scenario level. "
            "Premium estimate is indicative and uses the current Delta and Gamma."
            if projection.get("projection_status") == "estimated"
            else projection.get("projection_reason")
        ),
    }


def build_compact_snapshot(raw: dict, index_name: str = "NIFTY") -> dict:
    """Build a stable analysis snapshot and calculate source-backed scenarios."""
    now = datetime.now(IST)
    spot = _number(raw.get("last_price"))
    rows = raw.get("option_chain") or []
    if raw.get("status") != "ok" or spot is None:
        return {
            "status": "error",
            "ts_ist": now.isoformat(timespec="seconds"),
            "index": index_name,
            "instrument_key": raw.get("instrument_key", settings.instrument_key),
            "spot": spot,
            "expiry": raw.get("nearest_expiry"),
            "error": raw.get("error") or "Spot price or option-chain data unavailable",
            "option_chain_count": len(rows),
        }

    focused = [
        row for row in rows
        if _number(row.get("strike_price")) is not None
        and abs(float(row["strike_price"]) - spot) <= settings.focus_window
    ]
    if not focused:
        focused = rows

    chain = []
    call_oi = put_oi = 0.0
    call_prev_oi = put_prev_oi = 0.0
    for row in focused:
        strike = _number(row.get("strike_price"))
        if strike is None:
            continue
        call = _side_metrics(row, "call_options")
        put = _side_metrics(row, "put_options")
        call_oi += call["oi"] or 0.0
        put_oi += put["oi"] or 0.0
        call_prev_oi += call["prev_oi"] or 0.0
        put_prev_oi += put["prev_oi"] or 0.0
        chain.append({
            "strike": strike,
            "pcr": _number(row.get("pcr")),
            "call": call,
            "put": put,
        })

    atm = min(chain, key=lambda item: abs(item["strike"] - spot)) if chain else None
    baseline_scenarios = [
        _build_scenario(chain, spot, move, raw.get("nearest_expiry"), index_name)
        for move in (settings.spot_moves or [])
        if _number(move) is not None and float(move) != 0
    ]

    return {
        "status": "ok",
        "index": index_name,
        "ts_ist": now.isoformat(timespec="seconds"),
        "instrument_key": raw.get("instrument_key", settings.instrument_key),
        "spot": spot,
        "expiry": raw.get("nearest_expiry"),
        "strike_range": raw.get("strike_range"),
        "lower_bound": raw.get("lower_bound"),
        "upper_bound": raw.get("upper_bound"),
        "option_chain_count": len(rows),
        "focused_strike_count": len(chain),
        "call_oi": call_oi,
        "put_oi": put_oi,
        "call_prev_oi": call_prev_oi,
        "put_prev_oi": put_prev_oi,
        "pcr_oi": round(put_oi / call_oi, 4) if call_oi else None,
        "atm_strike": atm["strike"] if atm else None,
        "projection_horizon_minutes": settings.horizon_minutes,
        "option_chain": chain,
        "baseline_scenarios": baseline_scenarios,
    }


def is_quiet_tick(previous: dict | None, current: dict) -> bool:
    """Return True only when spot and aggregate OI changes are below thresholds."""
    if not previous or previous.get("status") != "ok" or current.get("status") != "ok":
        return False

    previous_spot = _number(previous.get("spot"))
    current_spot = _number(current.get("spot"))
    if previous_spot is None or current_spot is None:
        return False

    spot_quiet = abs(current_spot - previous_spot) < settings.min_spot_move_for_agy
    oi_changes = []
    for key in ("call_oi", "put_oi"):
        old = _number(previous.get(key))
        new = _number(current.get(key))
        if old is not None and new is not None:
            if old == 0:
                oi_changes.append(0.0 if new == 0 else float("inf"))
            else:
                oi_changes.append(abs((new - old) / old) * 100.0)

    oi_quiet = not oi_changes or max(oi_changes) < settings.min_oi_change_pct_for_agy
    quiet = spot_quiet and oi_quiet
    if not quiet:
        logger.info(
            "Market change detected: spot_move=%.2f points, max_oi_change_pct=%s",
            abs(current_spot - previous_spot),
            round(max(oi_changes), 3) if oi_changes else "unavailable",
        )
    return quiet
