"""Pine Script v5-compatible Supertrend and stop-loss calculations."""
from __future__ import annotations
import logging
import math
from typing import Any, Iterable

logger = logging.getLogger(__name__)


class SupertrendCalculationError(ValueError):
    pass


def _build_reference_calculation(signal: str, signal_price: float, trigger_price: float) -> dict[str, Any] | None:
    if not (math.isfinite(signal_price) and math.isfinite(trigger_price)):
        raise ValueError("signal or trigger price is not finite")
    if signal == "sell":
        target, factor = "enter_at", 0.618
        formula = "signal_price - 0.618 * (trigger_price - signal_price)"
    elif signal == "buy":
        target, factor = "sell_at", 1.618
        formula = "signal_price - 1.618 * (trigger_price - signal_price)"
    else:
        return None
    expression = f"{repr(signal_price)} - {repr(factor)} * ({repr(trigger_price)} - {repr(signal_price)})"
    return {"target": target, "formula": formula,
            "inputs": {"signal_price": signal_price, "trigger_price": trigger_price, "multiplier": factor},
            "expression": expression,
            "result": round(signal_price - factor * (trigger_price - signal_price), 4)}


def _true_ranges(candles: list[dict[str, Any]]) -> list[float]:
    result, previous_close = [], None
    for candle in candles:
        high, low, close = float(candle["high"]), float(candle["low"]), float(candle["close"])
        tr = high-low if previous_close is None else max(high-low, abs(high-previous_close), abs(low-previous_close))
        result.append(max(0.0, tr))
        previous_close = close
    return result


def _atr_values(trs: list[float], period: int, change_atr: bool) -> list[float | None]:
    out: list[float | None] = [None] * len(trs)
    if change_atr:
        seed, previous = [], None
        for i, tr in enumerate(trs):
            if previous is None:
                seed.append(tr)
                if len(seed) == period:
                    previous = sum(seed) / period
                    out[i] = previous
            else:
                previous = (previous * (period - 1) + tr) / period
                out[i] = previous
    else:
        window = []
        for i, tr in enumerate(trs):
            window.append(tr)
            if len(window) > period:
                window.pop(0)
            if len(window) == period:
                out[i] = sum(window) / period
    return out


def _source_value(candle: dict[str, Any], source: str) -> float:
    high, low, close = float(candle["high"]), float(candle["low"]), float(candle["close"])
    open_price = float(candle.get("open", close))
    if source == "close":
        return close
    if source == "hlc3":
        return (high + low + close) / 3.0
    if source == "ohlc4":
        return (open_price + high + low + close) / 4.0
    return (high + low) / 2.0


def calculate_stoploss(
    signal: str, entry_price: float, atr_at_signal: float, supertrend_line: float,
    mode: str = "ATR", atr_multiplier: float = 1.5, percent: float = 1.0,
    fixed_ticks: int = 50, tick_size: float = 0.05,
) -> dict[str, Any]:
    """Pine formulas for ATR, Percent, Fixed Ticks and Supertrend Line modes."""
    signal = str(signal).lower()
    mode_key = str(mode).strip().lower().replace("_", " ")
    if signal not in {"buy", "sell"}:
        raise SupertrendCalculationError("signal must be buy or sell")
    if not all(math.isfinite(float(v)) for v in (entry_price, atr_at_signal, supertrend_line, atr_multiplier, percent, tick_size)):
        raise SupertrendCalculationError("stop-loss inputs must be finite")
    if atr_multiplier <= 0 or percent <= 0 or fixed_ticks < 1 or tick_size <= 0:
        raise SupertrendCalculationError("invalid stop-loss configuration")
    fallback = atr_multiplier * max(0.0, atr_at_signal)
    if mode_key == "atr":
        distance = fallback
        stop = entry_price - distance if signal == "buy" else entry_price + distance
    elif mode_key == "percent":
        distance = entry_price * percent / 100.0
        stop = entry_price - distance if signal == "buy" else entry_price + distance
    elif mode_key == "fixed ticks":
        distance = tick_size * fixed_ticks
        stop = entry_price - distance if signal == "buy" else entry_price + distance
    elif mode_key == "supertrend line":
        stop, distance = supertrend_line, abs(entry_price - supertrend_line)
    else:
        raise SupertrendCalculationError("stop-loss mode must be ATR, Percent, Fixed Ticks, or Supertrend Line")
    label = {"atr":"ATR", "percent":"Percent", "fixed ticks":"Fixed Ticks", "supertrend line":"Supertrend Line"}[mode_key]
    return {"stoploss": round(float(stop), 4), "stoploss_mode": label,
            "stoploss_calculation": {"mode": label, "entry_price": float(entry_price),
                "atr_at_signal": float(atr_at_signal), "atr_multiplier": float(atr_multiplier),
                "percent": float(percent), "fixed_ticks": int(fixed_ticks),
                "tick_size": float(tick_size), "supertrend_line": float(supertrend_line),
                "distance": round(float(distance), 6)}}


def calculate_supertrend(
    candles: Iterable[dict[str, Any]], period: int = 10, multiplier: float = 3.0,
    change_atr: bool = True, source: str = "hl2", stoploss_mode: str = "ATR",
    stoploss_atr_multiplier: float = 1.5, stoploss_percent: float = 1.0,
    stoploss_fixed_ticks: int = 50, tick_size: float = 0.05,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Match Pine v5 srcVal(), ATR, trailing bands and source-based flip conditions."""
    rows = sorted([dict(c) for c in candles if c.get("timestamp") is not None],
                  key=lambda c: str(c.get("timestamp")))
    source = str(source).strip().lower()
    if period < 1:
        raise SupertrendCalculationError("ATR period must be >= 1")
    if not math.isfinite(multiplier) or multiplier <= 0:
        raise SupertrendCalculationError("ATR multiplier must be finite and > 0")
    if source not in {"hl2", "close", "hlc3", "ohlc4"}:
        raise SupertrendCalculationError("source must be hl2, close, hlc3, or ohlc4")
    if not rows:
        return [], {"trend": 1, "supertrend": None, "atr": None, "last_ts": None, "last_close": None, "source": source}
    try:
        for c in rows:
            for field in ("high", "low", "close"):
                c[field] = float(c[field])
            c["open"] = float(c.get("open", c["close"]))
            if not all(math.isfinite(c[f]) for f in ("open", "high", "low", "close")):
                raise ValueError("non-finite OHLC")
    except (KeyError, TypeError, ValueError) as exc:
        raise SupertrendCalculationError("Candles require finite numeric open, high, low and close") from exc

    atrs = _atr_values(_true_ranges(rows), period, change_atr)
    prev_up = prev_dn = prev_close = None
    trend, last_line, last_atr = 1, None, None
    signals: list[dict[str, Any]] = []
    for i, candle in enumerate(rows):
        atr, close = atrs[i], candle["close"]
        src_now = _source_value(candle, source)
        if atr is None:
            prev_close = close
            continue
        up_raw, dn_raw = src_now - multiplier * atr, src_now + multiplier * atr
        up_prev = prev_up if prev_up is not None else up_raw
        dn_prev = prev_dn if prev_dn is not None else dn_raw
        up_now = max(up_raw, up_prev) if prev_close is not None and prev_close > up_prev else up_raw
        dn_now = min(dn_raw, dn_prev) if prev_close is not None and prev_close < dn_prev else dn_raw
        prev_trend = trend if trend != 0 else 1
        new_trend = prev_trend
        if prev_trend == -1 and src_now > dn_prev:
            new_trend = 1
        elif prev_trend == 1 and src_now < up_prev:
            new_trend = -1
        if new_trend != prev_trend:
            signal = "buy" if new_trend == 1 else "sell"
            trigger = up_now if signal == "buy" else dn_now
            entry = close
            record: dict[str, Any] = {
                "signal": signal, "price": round(float(trigger), 4),
                "entry_price": round(float(entry), 4),
                "supertrend_line": round(float(trigger), 4),
                "atr_at_signal": round(float(atr), 6),
                "confirmed_time": candle.get("timestamp"),
                "confirmed_time_price": round(float(entry), 4),
            }
            try:
                reference = _build_reference_calculation(signal, entry, trigger)
                if reference:
                    record[reference["target"]] = reference["result"]
                    record["reference_calculation"] = reference
                record.update(calculate_stoploss(
                    signal, entry, atr, trigger, mode=stoploss_mode,
                    atr_multiplier=stoploss_atr_multiplier, percent=stoploss_percent,
                    fixed_ticks=stoploss_fixed_ticks, tick_size=tick_size))
            except (TypeError, ValueError, OverflowError):
                logger.warning("Supertrend signal metadata calculation failed signal=%s timestamp=%s",
                               signal, candle.get("timestamp"), exc_info=True)
            signals.append(record)
        trend = new_trend
        last_line, last_atr = (up_now if trend == 1 else dn_now), atr
        prev_up, prev_dn, prev_close = up_now, dn_now, close
    return signals, {"trend": trend,
        "supertrend": round(last_line, 4) if last_line is not None else None,
        "atr": round(last_atr, 6) if last_atr is not None else None,
        "last_ts": rows[-1].get("timestamp"),
        "last_close": round(float(rows[-1]["close"]), 4), "source": source}


def signal_identity(signal: dict[str, Any]) -> tuple[str, str]:
    return str(signal.get("signal", "")).lower(), str(signal.get("confirmed_time", ""))
