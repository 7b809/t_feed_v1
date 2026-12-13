"""Pine-oriented indicator calculations used by XM-TradeEdgePro."""
from __future__ import annotations

import math
from typing import Any


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def ema(values: list[float], length: int) -> list[float | None]:
    """TradingView ta.ema recurrence, initialized from the first valid source."""
    out: list[float | None] = [None] * len(values)
    if length <= 0:
        raise ValueError("EMA length must be positive")
    if not values:
        return out
    alpha = 2.0 / (length + 1.0)
    current = None
    for i, value in enumerate(values):
        current = float(value) if current is None else alpha * float(value) + (1.0 - alpha) * current
        out[i] = current
    return out


def rma(values: list[float | None], length: int) -> list[float | None]:
    """Wilder RMA with SMA seed, matching ta.rma/ta.atr warm-up semantics."""
    out: list[float | None] = [None] * len(values)
    if length <= 0:
        raise ValueError("RMA length must be positive")
    valid: list[float] = []
    seed_index = None
    for i, value in enumerate(values):
        if value is None:
            continue
        valid.append(float(value))
        if len(valid) == length:
            current = sum(valid) / length
            seed_index = i
            out[i] = current
            break
    if seed_index is None:
        return out
    for i in range(seed_index + 1, len(values)):
        value = values[i]
        if value is None:
            out[i] = out[i - 1]
            continue
        current = (out[i - 1] * (length - 1) + float(value)) / length
        out[i] = current
    return out


def wma(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if length <= 0:
        raise ValueError("WMA length must be positive")
    denom = length * (length + 1) / 2
    for i in range(length - 1, len(values)):
        window = values[i - length + 1:i + 1]
        out[i] = sum(v * (j + 1) for j, v in enumerate(window)) / denom
    return out


def hma(values: list[float], length: int) -> list[float | None]:
    half = max(1, length // 2)
    root = max(1, int(math.sqrt(length)))
    fast = wma(values, half)
    slow = wma(values, length)
    diff = [
        (2 * fast[i] - slow[i]) if fast[i] is not None and slow[i] is not None else None
        for i in range(len(values))
    ]
    out: list[float | None] = [None] * len(values)
    compact_start = next((i for i, v in enumerate(diff) if v is not None), len(values))
    compact = [float(v) for v in diff[compact_start:] if v is not None]
    compact_wma = wma(compact, root)
    for j, value in enumerate(compact_wma):
        idx = compact_start + j
        if value is not None:
            out[idx] = value
    return out


def true_range(bars: list[dict[str, Any]]) -> list[float | None]:
    out: list[float | None] = []
    previous_close = None
    for bar in bars:
        high, low = _number(bar["high"]), _number(bar["low"])
        close = _number(bar["close"])
        if previous_close is None:
            out.append(high - low)
        else:
            out.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
        previous_close = close
    return out


def atr(bars: list[dict[str, Any]], length: int) -> list[float | None]:
    return rma(true_range(bars), length)


def rsi(values: list[float], length: int = 14) -> list[float | None]:
    gains: list[float | None] = [None]
    losses: list[float | None] = [None]
    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = rma(gains, length)
    avg_loss = rma(losses, length)
    out: list[float | None] = [None] * len(values)
    for i, (gain, loss) in enumerate(zip(avg_gain, avg_loss)):
        if gain is None or loss is None:
            continue
        if loss == 0:
            out[i] = 100.0 if gain > 0 else 50.0
        elif gain == 0:
            out[i] = 0.0
        else:
            rs = gain / loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def dmi_adx(bars: list[dict[str, Any]], di_length: int = 14, adx_length: int = 14):
    plus_dm: list[float | None] = [None]
    minus_dm: list[float | None] = [None]
    for i in range(1, len(bars)):
        up = _number(bars[i]["high"]) - _number(bars[i - 1]["high"])
        down = _number(bars[i - 1]["low"]) - _number(bars[i]["low"])
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    tr = true_range(bars)
    sm_tr, sm_plus, sm_minus = rma(tr, di_length), rma(plus_dm, di_length), rma(minus_dm, di_length)
    plus_di: list[float | None] = [None] * len(bars)
    minus_di: list[float | None] = [None] * len(bars)
    dx: list[float | None] = [None] * len(bars)
    for i in range(len(bars)):
        if sm_tr[i] is None or sm_tr[i] == 0 or sm_plus[i] is None or sm_minus[i] is None:
            continue
        plus_di[i] = 100.0 * sm_plus[i] / sm_tr[i]
        minus_di[i] = 100.0 * sm_minus[i] / sm_tr[i]
        denom = plus_di[i] + minus_di[i]
        dx[i] = 100.0 * abs(plus_di[i] - minus_di[i]) / denom if denom else 0.0
    return plus_di, minus_di, rma(dx, adx_length)


def custom_supertrend(bars: list[dict[str, Any]], factor: float, length: int) -> list[float | None]:
    """Port of Pine calcSupertrend(src=ohlc4, factor, len)."""
    atr_values = atr(bars, length)
    out: list[float | None] = [None] * len(bars)
    lower_prev = 0.0
    upper_prev = 0.0
    direction_prev: int | None = None
    for i, bar in enumerate(bars):
        av = atr_values[i]
        if av is None:
            continue
        src = (_number(bar["open"]) + _number(bar["high"]) +
               _number(bar["low"]) + _number(bar["close"])) / 4.0
        close = _number(bar["close"])
        previous_close = _number(bars[i - 1]["close"]) if i else 0.0
        lower = src - factor * av
        upper = src + factor * av
        lower = lower if (lower > lower_prev or previous_close < lower_prev) else lower_prev
        upper = upper if (upper < upper_prev or previous_close > upper_prev) else upper_prev
        if direction_prev is None:
            direction = -1 if close < lower else 1
        elif direction_prev == -1:
            direction = 1 if close > upper else -1
        else:
            direction = -1 if close < lower else 1
        out[i] = lower if direction == 1 else upper
        lower_prev, upper_prev, direction_prev = lower, upper, direction
    return out


def calculate_series(bars: list[dict[str, Any]], trend_cloud_factor: float = 4.0) -> list[dict[str, Any]]:
    """Return bars enriched with XM-TradeEdgePro default indicator values."""
    if not bars:
        return []
    closes = [_number(b["close"]) for b in bars]
    volumes = [_number(b.get("volume")) for b in bars]
    ema150, ema250, ema200 = ema(closes, 150), ema(closes, 250), ema(closes, 200)
    hma55 = hma(closes, 55)
    macd_fast, macd_slow = ema(closes, 12), ema(closes, 26)
    macd_line: list[float | None] = [
        (macd_fast[i] - macd_slow[i]) if macd_fast[i] is not None and macd_slow[i] is not None else None
        for i in range(len(bars))
    ]
    macd_signal: list[float | None] = [None] * len(bars)
    valid_macd = [float(v) for v in macd_line if v is not None]
    valid_signal = ema(valid_macd, 9)
    valid_index = 0
    for i, value in enumerate(macd_line):
        if value is not None:
            macd_signal[i] = valid_signal[valid_index]
            valid_index += 1
    macd_hist = [
        (macd_line[i] - macd_signal[i]) if macd_line[i] is not None and macd_signal[i] is not None else None
        for i in range(len(bars))
    ]
    rsi14 = rsi(closes, 14)
    atr10, atr14, atr200 = atr(bars, 10), atr(bars, 14), atr(bars, 200)
    supertrend = custom_supertrend(bars, 5.0, 10)
    trend_cloud = custom_supertrend(bars, trend_cloud_factor, 10)
    _, _, adx = dmi_adx(bars, 14, 14)
    vol25, vol26 = ema(volumes, 25), ema(volumes, 26)
    channel: list[int] = [0] * len(bars)
    for i in range(len(bars)):
        if i >= 30:
            hh = max(_number(x["high"]) for x in bars[i - 30:i])
            ll = min(_number(x["low"]) for x in bars[i - 30:i])
            channel[i] = 1 if closes[i] > hh else -1 if closes[i] < ll else channel[i - 1]
        elif i:
            channel[i] = channel[i - 1]
    trend_state: list[int] = [0] * len(bars)
    trend_band: float | None = None
    state = 0
    for i, close in enumerate(closes):
        if ema200[i] is None or atr200[i] is None:
            continue
        band = atr200[i] * 2.0
        if trend_band is None:
            state = 1 if close > ema200[i] else -1
            trend_band = ema200[i] - band if state == 1 else ema200[i] + band
        if state == 1:
            trend_band = ema200[i] - band
            if close < trend_band:
                state = -1
        else:
            trend_band = ema200[i] + band
            if close > trend_band:
                state = 1
        trend_state[i] = state
    result: list[dict[str, Any]] = []
    for i, raw in enumerate(bars):
        item = dict(raw)
        item.update({
            "rsi": rsi14[i], "ema150": ema150[i], "ema250": ema250[i],
            "ema200": ema200[i], "hma55": hma55[i],
            "macd_hist": macd_hist[i], "adx": adx[i],
            "atr10": atr10[i], "atr14": atr14[i], "atr200": atr200[i],
            "supertrend": supertrend[i], "trend_cloud": trend_cloud[i],
            "maintrend": channel[i], "trend_state": trend_state[i],
            "volume_ema25": vol25[i], "volume_ema26": vol26[i],
        })
        result.append(item)
    return result
