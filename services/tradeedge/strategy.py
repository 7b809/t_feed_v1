"""Pure strategy logic: candle building, confirmed-close signals and trade lifecycle."""
from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo


def parse_time(value: Any) -> datetime | None:
    tz = ZoneInfo("Asia/Kolkata")
    if value is None:
        return None
    try:
        number = float(value)
        if number > 1e12:
            number /= 1000
        if number > 1e9:
            return datetime.fromtimestamp(number, tz)
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)


def detect_signal(current: dict, previous: dict, filters: dict) -> dict | None:
    st, pst = current.get("supertrend"), previous.get("supertrend")
    if st is None or pst is None:
        return None
    close, prev_close = float(current["close"]), float(previous["close"])
    bull = prev_close <= float(pst) and close > float(st)
    bear = prev_close >= float(pst) and close < float(st)
    if not (bull or bear):
        return None
    if filters.get("strong_signals_only"):
        ema200 = current.get("ema200")
        if ema200 is None or (bull and close <= ema200) or (bear and close >= ema200):
            return None
    if filters.get("consolidation_filter") and (current.get("adx") is None or current["adx"] <= 20):
        return None
    if filters.get("high_volume_filter"):
        a, b = current.get("volume_ema25"), current.get("volume_ema26")
        if a is None or b in (None, 0) or (a - b) / b <= 0:
            return None
    if filters.get("trend_cloud_filter"):
        if filters.get("trend_cloud_period", "New") == "New":
            a, b = current.get("ema150"), current.get("ema250")
            if a is None or b is None or (bull and a <= b) or (bear and a >= b):
                return None
        else:
            cloud = current.get("trend_cloud")
            if cloud is None or (bull and close <= cloud) or (bear and close >= cloud):
                return None
    trend = int(current.get("trend_state") or 0)
    return {
        "event_type": "ENTRY",
        "signal": ("STRONG_BUY" if bull and trend == 1 else
                   "STRONG_SELL" if bear and trend == -1 else "BUY" if bull else "SELL"),
        "side": "LONG" if bull else "SHORT",
        "price": close,
        "timestamp": current["timestamp"],
        "trend_state": "BULLISH" if trend == 1 else "BEARISH" if trend == -1 else "NEUTRAL",
    }


class MinuteCandleBuilder:
    """Builds completed bars; the first observed partial minute is discarded."""
    def __init__(self):
        self.current = None
        self.discard_first = True

    def update(self, timestamp, ltp, volume=None, snapshot=None):
        dt = parse_time(timestamp)
        if dt is None:
            return None
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        snap_ts = next((snapshot.get(k) for k in ("timestamp", "start_time", "ts", "time")
                        if snapshot.get(k) is not None), None)
        snap_dt = parse_time(snap_ts) if snap_ts is not None else None
        minute = (snap_dt or dt).replace(second=0, microsecond=0)
        try:
            price = float(snapshot.get("close", ltp))
            op = float(snapshot.get("open", price))
            hi = float(snapshot.get("high", price))
            lo = float(snapshot.get("low", price))
            vol = float(snapshot.get("volume", volume or 0))
        except (TypeError, ValueError):
            return None
        completed = None
        if self.current and minute > self.current["minute"]:
            if not self.discard_first:
                completed = {**self.current, "timestamp": self.current["minute"].isoformat()}
                completed.pop("minute", None)
            self.current = None
            self.discard_first = False
        elif self.current and minute < self.current["minute"]:
            return None
        if self.current is None:
            self.current = {"minute": minute, "open": op, "high": hi,
                            "low": lo, "close": price, "volume": vol}
        elif snapshot:
            self.current.update(open=op, high=hi, low=lo, close=price, volume=vol)
        else:
            self.current["high"] = max(self.current["high"], price)
            self.current["low"] = min(self.current["low"], price)
            self.current["close"] = price
        return completed

    def reset(self):
        self.current = None
        self.discard_first = True


class TradeLifecycle:
    def __init__(self, state=None, instrument_tag="NIFTY"):
        self.state = dict(state or {})
        self.instrument_tag = "".join(ch if ch.isalnum() else "_" for ch in str(instrument_tag or "NIFTY"))[:48] or "NIFTY"
        self.state.setdefault("signal_seq", 0)
        self.state.setdefault("active_trade", None)

    def on_bar(self, bar, signal):
        events = []
        if signal:
            atr14 = bar.get("atr14")
            if atr14 is None:
                return events
            self.state["signal_seq"] += 1
            seq = self.state["signal_seq"]
            side, entry = signal["side"], float(signal["price"])
            stamp = parse_time(signal["timestamp"])
            if stamp is None:
                raise ValueError("Signal timestamp is invalid")
            trade_id = f"{self.instrument_tag}_{side}_{stamp.strftime('%Y%m%d_%H%M%S')}_IST_{seq:04d}"
            band = float(atr14) * 2.2
            stop = float(bar["low"]) - band if side == "LONG" else float(bar["high"]) + band
            risk = abs(entry - stop)
            trade = {
                "trade_id": trade_id, "signal_seq": seq, "side": side,
                "signal": signal["signal"], "entry_price": entry,
                "entry_time": signal["timestamp"], "initial_sl": stop,
                "trailing_sl": None,
                "tp1": entry + risk if side == "LONG" else entry - risk,
                "tp2": entry + 2 * risk if side == "LONG" else entry - 2 * risk,
                "tp3": entry + 3 * risk if side == "LONG" else entry - 3 * risk,
                "tp1_sent": False, "tp2_sent": False, "tp3_sent": False,
                "sl_sent": False, "is_open": True,
                "previous_high": float(bar["high"]), "previous_low": float(bar["low"]),
            }
            self.state["active_trade"] = trade
            events.append({**signal, **trade, "event_type": "ENTRY"})
            return events

        trade = self.state.get("active_trade")
        if not trade or not trade.get("is_open"):
            return events
        side = trade["side"]
        high, low = float(bar["high"]), float(bar["low"])
        prev_high = float(trade.get("previous_high", high))
        prev_low = float(trade.get("previous_low", low))
        stop = float(trade.get("trailing_sl") or trade["initial_sl"])
        sl_hit = prev_low >= stop and low < stop if side == "LONG" else prev_high <= stop and high > stop
        if sl_hit and not trade["sl_sent"]:
            trade["sl_sent"] = True
            trade["is_open"] = False
            events.append({"event_type": "SL", **trade, "price": stop, "timestamp": bar["timestamp"]})
            return events
        for name, flag in (("tp1", "tp1_sent"), ("tp2", "tp2_sent"), ("tp3", "tp3_sent")):
            target = float(trade[name])
            hit = prev_high <= target and high > target if side == "LONG" else prev_low >= target and low < target
            if hit and not trade[flag]:
                trade[flag] = True
                events.append({"event_type": name.upper(), **trade,
                               "price": target, "timestamp": bar["timestamp"]})
        trade["previous_high"], trade["previous_low"] = high, low
        # Pine behavior: TP3 does not close the active trade.
        return events

    def snapshot(self):
        return dict(self.state)
