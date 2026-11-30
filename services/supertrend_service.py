"""Pine Script-compatible Supertrend calculation for confirmed OHLC candles."""
from __future__ import annotations
import math
from typing import Any

def _number(candle: dict[str, Any], key: str) -> float:
    value = float(candle[key])
    if not math.isfinite(value):
        raise ValueError(f"Candle field '{key}' must be finite.")
    return value

def _true_range(high: float, low: float, previous_close: float | None) -> float:
    if previous_close is None:
        return high - low
    return max(high - low, abs(high - previous_close), abs(low - previous_close))

def get_confirmed_supertrend_signals(
    candles: list[dict[str, Any]],
    *,
    atr_period: int = 10,
    multiplier: float = 3.0,
    source: str = "hl2",
) -> list[dict[str, Any]]:
    """Return every confirmed trend-change signal in chronological order.

    Defaults mirror the supplied Pine Script: ATR(10), multiplier 3.0,
    HL2 source, Wilder/RMA ATR (changeATR=true), initial trend=1.
    """
    if atr_period < 1:
        raise ValueError("atr_period must be positive.")
    if not math.isfinite(float(multiplier)) or multiplier <= 0:
        raise ValueError("multiplier must be finite and positive.")
    if source not in {"hl2", "close", "hlc3", "ohlc4"}:
        raise ValueError("source must be hl2, close, hlc3 or ohlc4.")
    rows: list[dict[str, Any]] = []
    for candle in candles:
        high, low = _number(candle, "high"), _number(candle, "low")
        close, open_price = _number(candle, "close"), _number(candle, "open")
        if high < low:
            raise ValueError("Candle high cannot be below candle low.")
        selected_source = (
            (high + low) / 2.0 if source == "hl2"
            else close if source == "close"
            else (high + low + close) / 3.0 if source == "hlc3"
            else (open_price + high + low + close) / 4.0
        )
        rows.append({**candle, "_high": high, "_low": low, "_close": close, "_source": selected_source})
    if len(rows) < atr_period:
        return []

    true_ranges: list[float] = []
    previous_close: float | None = None
    for row in rows:
        true_ranges.append(_true_range(row["_high"], row["_low"], previous_close))
        previous_close = row["_close"]

    atr_values: list[float | None] = [None] * len(rows)
    seed_index = atr_period - 1
    atr_values[seed_index] = sum(true_ranges[:atr_period]) / atr_period
    for index in range(atr_period, len(rows)):
        prior_atr = atr_values[index - 1]
        assert prior_atr is not None
        atr_values[index] = (prior_atr * (atr_period - 1) + true_ranges[index]) / atr_period

    trend = 1
    previous_upper: float | None = None
    previous_lower: float | None = None
    previous_close = None
    signals: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        atr = atr_values[index]
        close = row["_close"]
        if atr is not None:
            basic_upper = row["_source"] - (multiplier * atr)
            basic_lower = row["_source"] + (multiplier * atr)
            upper1 = previous_upper if previous_upper is not None else basic_upper
            lower1 = previous_lower if previous_lower is not None else basic_lower
            final_upper = max(basic_upper, upper1) if previous_close is not None and previous_close > upper1 else basic_upper
            final_lower = min(basic_lower, lower1) if previous_close is not None and previous_close < lower1 else basic_lower
            prior_trend = trend
            if trend == -1 and close > lower1:
                trend = 1
            elif trend == 1 and close < upper1:
                trend = -1
            if trend != prior_trend:
                signals.append({
                    "signal_type": "BULLISH" if trend == 1 else "BEARISH",
                    "price": close,
                    "time": row.get("timestamp"),
                })
            previous_upper, previous_lower = final_upper, final_lower
        previous_close = close
    return signals



def get_last_confirmed_supertrend_signal(
    candles: list[dict[str, Any]],
    *,
    atr_period: int = 10,
    multiplier: float = 3.0,
    source: str = "hl2",
) -> dict[str, Any]:
    """Return the latest confirmed trend transition or a null signal object."""
    signals = get_confirmed_supertrend_signals(
        candles,
        atr_period=atr_period,
        multiplier=multiplier,
        source=source,
    )
    return signals[-1] if signals else {"signal_type": None, "price": None, "time": None}
