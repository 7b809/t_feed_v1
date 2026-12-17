"""Faithful XM-TradeEdgePro calculation port from the supplied reference script."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
ST_FACTOR = 5.0
ST_LEN = 10
SL_ATR_LEN = 14
SL_ATR_MULT = 2.2
TP_MULTS = (1, 2, 3)
EMA_TREND_LEN = 200
ATR_TREND_LEN = 200
ATR_TREND_MULT = 2.0


def parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            parsed = datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc)
        elif isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=IST)
        return parsed.astimezone(IST)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def rma(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(alpha=1.0 / length, adjust=False, min_periods=1).mean()


def ema(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=length, adjust=False, min_periods=1).mean()


def atr_wilder(high: pd.Series, low: pd.Series, close: pd.Series, length: int) -> pd.Series:
    previous_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()],
        axis=1,
    ).max(axis=1)
    return rma(true_range, length)


def wma(series: pd.Series, length: int) -> pd.Series:
    weights = np.arange(1, length + 1, dtype=float)
    weights /= weights.sum()
    return series.rolling(length).apply(lambda values: np.dot(values, weights), raw=True)


def hma(series: pd.Series, length: int) -> pd.Series:
    half = int(length / 2)
    sqrt_length = int(round(np.sqrt(length)))
    raw = 2.0 * wma(series, half) - wma(series, length)
    return wma(raw, sqrt_length)


def rsi_wilder(close: pd.Series, length: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    average_gain = rma(gain, length)
    average_loss = rma(loss, length)
    relative_strength = average_gain / average_loss.replace(0, np.nan)
    return (100 - 100 / (1 + relative_strength)).fillna(100)


def macd_calc(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    macd_line = ema(close, fast) - ema(close, slow)
    signal_line = ema(macd_line, signal)
    return macd_line, signal_line, macd_line - signal_line


def dmi_adx(
    high: pd.Series, low: pd.Series, close: pd.Series,
    di_len: int = 14, adx_len: int = 14,
):
    up = high.diff()
    down = -low.diff()
    positive_dm = pd.Series(
        np.where((up > down) & (up > 0), up, 0.0), index=high.index
    )
    negative_dm = pd.Series(
        np.where((down > up) & (down > 0), down, 0.0), index=high.index
    )
    previous_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()],
        axis=1,
    ).max(axis=1)
    average_true_range = rma(true_range, di_len)
    positive_di = 100 * rma(positive_dm, di_len) / average_true_range
    negative_di = 100 * rma(negative_dm, di_len) / average_true_range
    dx = (
        100 * (positive_di - negative_di).abs()
        / (positive_di + negative_di).replace(0, np.nan)
    )
    return positive_di, negative_di, rma(dx, adx_len)


def crossover(a: pd.Series, b: pd.Series) -> pd.Series:
    return (a > b) & (a.shift(1) < b.shift(1))


def crossunder(a: pd.Series, b: pd.Series) -> pd.Series:
    return (a < b) & (a.shift(1) > b.shift(1))


def calc_supertrend(
    high: pd.Series, low: pd.Series, close: pd.Series,
    source: pd.Series, factor: float = ST_FACTOR, length: int = ST_LEN,
) -> pd.Series:
    """Faithful port of calcSupertrend() from the uploaded Pine-script port."""
    atr = atr_wilder(high, low, close, length).values
    upper_basic = (source + factor * atr).values
    lower_basic = (source - factor * atr).values
    close_values = close.values
    count = len(close_values)
    supertrend = np.full(count, np.nan)
    previous_upper = previous_lower = previous_st = np.nan

    for index in range(count):
        if np.isnan(upper_basic[index]) or np.isnan(lower_basic[index]):
            continue
        previous_close = close_values[index - 1] if index > 0 else close_values[index]
        if np.isnan(previous_lower):
            previous_lower = lower_basic[index]
        if np.isnan(previous_upper):
            previous_upper = upper_basic[index]
        new_lower = (
            lower_basic[index]
            if lower_basic[index] > previous_lower or previous_close < previous_lower
            else previous_lower
        )
        new_upper = (
            upper_basic[index]
            if upper_basic[index] < previous_upper or previous_close > previous_upper
            else previous_upper
        )
        if not np.isnan(previous_st) and abs(previous_st - previous_upper) < 1e-9:
            direction = 1 if close_values[index] > new_upper else -1
        else:
            direction = -1 if close_values[index] < new_lower else 1
        supertrend[index] = new_lower if direction == 1 else new_upper
        previous_st, previous_upper, previous_lower = (
            supertrend[index], new_upper, new_lower
        )
    return pd.Series(supertrend, index=source.index)


def compute_trend_state(
    close: pd.Series, high: pd.Series, low: pd.Series,
    ema_len: int = EMA_TREND_LEN, atr_len: int = ATR_TREND_LEN,
    atr_mult: float = ATR_TREND_MULT,
):
    """Faithful port of the Pine EMA + ATR trend-state loop."""
    ema_values = ema(close, ema_len).values
    atr_band = (atr_wilder(high, low, close, atr_len) * atr_mult).values
    close_values = close.values
    trend = np.zeros(len(close_values), dtype=int)
    band = np.full(len(close_values), np.nan)
    initialized = False
    previous_trend = 0

    for index in range(len(close_values)):
        if np.isnan(ema_values[index]) or np.isnan(atr_band[index]):
            continue
        if not initialized:
            if close_values[index] > ema_values[index]:
                band[index] = ema_values[index] - atr_band[index]
                trend[index] = 1
            else:
                band[index] = ema_values[index] + atr_band[index]
                trend[index] = -1
            initialized = True
            previous_trend = trend[index]
        elif previous_trend == 1:
            band[index] = ema_values[index] - atr_band[index]
            trend[index] = -1 if close_values[index] < band[index] else 1
            previous_trend = trend[index]
        else:
            band[index] = ema_values[index] + atr_band[index]
            trend[index] = 1 if close_values[index] > band[index] else -1
            previous_trend = trend[index]
    return pd.Series(trend, index=close.index), pd.Series(band, index=close.index)


def _round_entry_to_ten(entry: float, signal: str) -> float:
    """Round only the published entry to a 10-point level by signal direction."""
    signal_name = str(signal).strip().upper().replace("_", " ")
    rounding = (
        ROUND_CEILING if signal_name in {"BUY", "STRONG BUY"}
        else ROUND_FLOOR if signal_name in {"SELL", "STRONG SELL"}
        else None
    )
    if rounding is None:
        return round(float(entry), 2)
    rounded = (Decimal(str(round(float(entry), 2))) / Decimal("10")).to_integral_value(
        rounding=rounding
    ) * Decimal("10")
    return float(rounded)


def _safe_float(value: Any) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        result = float(value)
        return result if np.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def contract_type_for(meta: dict[str, Any], instrument_key: str = "") -> str:
    """Return the normalized contract type shared by index and option signals."""
    strike_type = str(
        meta.get("strike_type") or meta.get("option_type")
        or meta.get("instrument_type") or ""
    ).strip().upper()
    key = str(instrument_key or meta.get("instrument_key") or "")
    if strike_type == "INDEX" or key.startswith(("NSE_INDEX|", "BSE_INDEX|")):
        return "INDEX"
    if strike_type in {"CE", "PE"}:
        return strike_type

    # Some instrument-master rows expose CE/PE only in the trading symbol.
    symbol_parts = str(meta.get("trading_symbol") or "").replace("-", " ").split()
    if symbol_parts and symbol_parts[-1].upper() in {"CE", "PE"}:
        return symbol_parts[-1].upper()
    return strike_type or "UNKNOWN"


def _symbol_label(meta: dict[str, Any], instrument_key: str = "") -> str:
    """Build a readable, instrument-unique trade-ID prefix."""
    if contract_type_for(meta, instrument_key) == "INDEX":
        value = (
            meta.get("canonical") or meta.get("folder")
            or meta.get("underlying") or meta.get("trading_symbol") or "INDEX"
        )
    else:
        value = meta.get("trading_symbol")
        if not value:
            value = "_".join(str(part) for part in (
                meta.get("underlying"), meta.get("strike_price"),
                contract_type_for(meta, instrument_key), meta.get("expiry"),
            ) if part not in (None, ""))
        # Option contracts can share an underlying and timestamp. Include the
        # Upstox token so every option instrument has a distinct trade ID.
        key = str(instrument_key or meta.get("instrument_key") or "")
        token = key.split("|", 1)[-1] if "|" in key else ""
        if token:
            value = f"{value}_{token}"
    return "".join(ch if ch.isalnum() else "_" for ch in str(value)).strip("_").upper()



def calculate_tradeedge_signals(
    raw_candles: list[dict[str, Any]],
    instrument_key: str,
    meta: dict[str, Any],
    today_ist: date,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Calculate the uploaded XM-TradeEdgePro strategy over all supplied candles.
    Caller supplies warm-up history plus today's confirmed intraday candles.
    Signals are returned across the complete supplied candle window; today_ist
    is used only to calculate the separate current-session signal count.
    """
    rows: list[dict[str, Any]] = []
    for candle in raw_candles:
        ts = parse_ts(candle.get("timestamp"))
        if ts is None:
            continue
        try:
            close_value = float(candle["close"])
            row = {
                "timestamp": ts,
                "open": float(candle.get("open", close_value)),
                "high": float(candle["high"]),
                "low": float(candle["low"]),
                "close": close_value,
            }
            if not all(np.isfinite(row[name]) for name in ("open", "high", "low", "close")):
                continue
            rows.append(row)
        except (KeyError, TypeError, ValueError):
            continue

    if not rows:
        return [], {
            "last_ts": None,
            "last_close": None,
            "trend": 0,
            "candle_count": 0,
            "today_signal_count": 0,
        }

    frame = (
        pd.DataFrame(rows)
        .sort_values("timestamp")
        .drop_duplicates("timestamp", keep="last")
        .reset_index(drop=True)
    )
    opening, high, low, close = frame.open, frame.high, frame.low, frame.close
    ohlc4 = (opening + high + low + close) / 4.0

    # Pine-derived signal engine and indicator values.
    supertrend = calc_supertrend(high, low, close, ohlc4, ST_FACTOR, ST_LEN)
    bullish = crossover(close, supertrend)
    bearish = crossunder(close, supertrend)
    rsi_values = rsi_wilder(close, 14)
    ema150 = ema(close, 150)
    ema250 = ema(close, 250)
    hma55 = hma(close, 55)
    _, _, macd_histogram = macd_calc(close, 12, 26, 9)
    _, _, adx = dmi_adx(high, low, close, 14, 14)
    trend_state, _ = compute_trend_state(
        close, high, low, EMA_TREND_LEN, ATR_TREND_LEN, ATR_TREND_MULT
    )

    # Sequential ATR stop state, exactly as in the supplied reference.
    atr14 = atr_wilder(high, low, close, SL_ATR_LEN)
    stop_band = atr14 * SL_ATR_MULT
    last_trigger: int | None = None
    atr_stop = np.full(len(frame), np.nan)
    for index in range(len(frame)):
        if bool(bullish.iloc[index]):
            last_trigger = 1
        elif bool(bearish.iloc[index]):
            last_trigger = 0
        trigger = 1 if last_trigger == 1 else 0
        if trigger == 1:
            atr_stop[index] = low.iloc[index] - stop_band.iloc[index]
        else:
            atr_stop[index] = high.iloc[index] + stop_band.iloc[index]

    symbol_label = _symbol_label(meta, instrument_key)
    contract_label = contract_type_for(meta, instrument_key)
    expiry_label = meta.get("expiry")
    if expiry_label in ("", "—"):
        expiry_label = None

    signals: list[dict[str, Any]] = []
    signal_numbers_by_date: dict[date, int] = {}
    for index in range(len(frame)):
        if not (bool(bullish.iloc[index]) or bool(bearish.iloc[index])):
            continue
        ts: datetime = frame.timestamp.iloc[index]
        # Preserve the original per-session numbering and trade IDs while
        # retaining signals from every date in the calculation window.
        signal_number = signal_numbers_by_date.get(ts.date(), 0) + 1
        signal_numbers_by_date[ts.date()] = signal_number
        is_bull = bool(bullish.iloc[index])
        side = "LONG" if is_bull else "SHORT"
        trend_value = int(trend_state.iloc[index])
        strong_buy = is_bull and trend_value == 1
        strong_sell = (not is_bull) and trend_value == -1
        # Keep direction machine-readable and independent from trend strength.
        signal_name = "BUY" if is_bull else "SELL"
        entry = float(close.iloc[index])
        stop = float(atr_stop[index])
        risk = entry - stop
        tp1, tp2, tp3 = (
            entry + risk * TP_MULTS[0],
            entry + risk * TP_MULTS[1],
            entry + risk * TP_MULTS[2],
        )
        trade_id = (
            f"{symbol_label}_{side}_{ts.strftime('%Y%m%d')}_"
            f"{ts.strftime('%H%M%S')}_IST_{signal_number:04d}"
        )
        signals.append({
            "instrument": instrument_key,
            "contract": contract_label,
            "expiry": expiry_label,
            "signal": signal_name,
            "side": side,
            "trade_id": trade_id,
            "signal_no": signal_number,
            "time": ts.strftime("%d-%b-%Y %I:%M:%S %p") + " IST",
            "timestamp_iso": ts.isoformat(),
            "price": round(entry, 2),
            "entry": _round_entry_to_ten(entry, signal_name),
            "initial_sl": round(stop, 2),
            "tp1": round(tp1, 2),
            "tp2": round(tp2, 2),
            "tp3": round(tp3, 2),
            "rsi": _safe_float(rsi_values.iloc[index]),
            "ema150": _safe_float(ema150.iloc[index]),
            "ema250": _safe_float(ema250.iloc[index]),
            "hma55": _safe_float(hma55.iloc[index]),
            "macd_histogram": _safe_float(macd_histogram.iloc[index]),
            "adx": _safe_float(adx.iloc[index]),
            "trend": trend_value,
        })

    today_signal_count = 0
    for signal in signals:
        signal_ts = parse_ts(signal.get("timestamp_iso"))
        if signal_ts is not None and signal_ts.date() == today_ist:
            today_signal_count += 1

    last = frame.iloc[-1]
    state = {
        "last_ts": last.timestamp.isoformat(),
        "last_close": float(last.close),
        "trend": int(trend_state.iloc[-1]),
        "supertrend": _safe_float(supertrend.iloc[-1]),
        "atr": _safe_float(atr14.iloc[-1]),
        "rsi": _safe_float(rsi_values.iloc[-1]),
        "ema150": _safe_float(ema150.iloc[-1]),
        "ema250": _safe_float(ema250.iloc[-1]),
        "hma55": _safe_float(hma55.iloc[-1]),
        "macd_histogram": _safe_float(macd_histogram.iloc[-1]),
        "adx": _safe_float(adx.iloc[-1]),
        "candle_count": len(frame),
        "today_signal_count": today_signal_count,
    }
    return signals, state
