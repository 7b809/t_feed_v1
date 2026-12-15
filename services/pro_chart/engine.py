"""Per-instrument Pro Chart analysis using the existing Pine-oriented TradeEdge math.

The browser supplies completed OHLCV bars from the existing chart history and
shared live WebSocket. All indicator, signal, risk and pivot calculations run
on the server. State is deliberately isolated by instrument key.
"""
from __future__ import annotations

import math
import threading
from collections import OrderedDict
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from services.tradeedge.indicator_calculator import calculate_series
from services.tradeedge.strategy import TradeLifecycle, detect_signal, parse_time

IST = ZoneInfo("Asia/Kolkata")
MAX_BARS = 5000
MAX_SIGNALS = 500


def _num(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def normalize_candles(raw: Any) -> list[dict[str, Any]]:
    """Accept normalized objects or Upstox [timestamp,O,H,L,C,V,OI] arrays."""
    if not isinstance(raw, list):
        raise ValueError("candles must be an array")
    by_time: dict[str, dict[str, Any]] = {}
    for row in raw[-MAX_BARS:]:
        try:
            if isinstance(row, (list, tuple)) and len(row) >= 5:
                timestamp, op, hi, lo, close = row[:5]
                volume = row[5] if len(row) > 5 else 0
            elif isinstance(row, dict):
                timestamp = row.get("timestamp") or row.get("time")
                op, hi, lo, close = row.get("open"), row.get("high"), row.get("low"), row.get("close")
                volume = row.get("volume", row.get("v", 0))
            else:
                continue
            dt = parse_time(timestamp)
            if dt is None:
                continue
            dt = dt.replace(second=0, microsecond=0)
            bar = {
                "timestamp": dt.isoformat(),
                "open": _num(op, float("nan")),
                "high": _num(hi, float("nan")),
                "low": _num(lo, float("nan")),
                "close": _num(close, float("nan")),
                "volume": max(0.0, _num(volume)),
            }
            if not all(math.isfinite(bar[k]) for k in ("open", "high", "low", "close")):
                continue
            if bar["high"] < max(bar["open"], bar["close"], bar["low"]):
                continue
            if bar["low"] > min(bar["open"], bar["close"], bar["high"]):
                continue
            by_time[bar["timestamp"]] = bar
        except (TypeError, ValueError, OverflowError):
            continue
    # Reject the currently-forming minute even if a client accidentally sends it.
    current_minute = datetime.now(IST).replace(second=0, microsecond=0)
    completed = [bar for key, bar in sorted(by_time.items()) if parse_time(key) < current_minute]
    return completed[-MAX_BARS:]


def calculate_pivots(candles: list[dict[str, Any]]) -> dict[str, float] | None:
    """Classic floor pivots from the most recent completed prior session."""
    if not candles:
        return None
    grouped: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for bar in candles:
        dt = parse_time(bar.get("timestamp"))
        if dt is None:
            continue
        grouped.setdefault(dt.astimezone(IST).date().isoformat(), []).append(bar)
    if len(grouped) < 2:
        return None
    previous = list(grouped.values())[-2]
    high = max(_num(x["high"]) for x in previous)
    low = min(_num(x["low"]) for x in previous)
    close = _num(previous[-1]["close"])
    pivot = (high + low + close) / 3.0
    span = high - low
    return {
        "H": high, "L": low, "AVG": (high + low) / 2.0, "P": pivot,
        "R1": 2.0 * pivot - low, "S1": 2.0 * pivot - high,
        "R2": pivot + span, "S2": pivot - span,
        "R3": high + 2.0 * (pivot - low),
        "S3": low - 2.0 * (high - pivot),
    }


class ProChartEngine:
    """Rebuildable per-instrument signal analysis cache (no order execution)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._bars: dict[str, list[dict[str, Any]]] = {}
        self._signals: dict[str, list[dict[str, Any]]] = {}
        self._filters: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _default_filters() -> dict[str, Any]:
        # These optional filters mirror the source Pine inputs (all default OFF).
        return {
            "strong_signals_only": False,
            "consolidation_filter": False,
            "high_volume_filter": False,
            "trend_cloud_filter": False,
            "trend_cloud_period": "New",
        }

    def analyze(
        self, instrument_key: str, raw_candles: Any,
        filters: dict[str, Any] | None = None,
        instrument_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = str(instrument_key or "").strip()
        if not key:
            raise ValueError("instrument_key is required")
        bars = normalize_candles(raw_candles)
        if len(bars) < 35:
            raise ValueError("At least 35 completed one-minute candles are required")
        active_filters = self._default_filters()
        if isinstance(filters, dict):
            for name in active_filters:
                if name in filters:
                    active_filters[name] = filters[name]
        active_filters["trend_cloud_period"] = (
            "Long term" if active_filters["trend_cloud_period"] == "Long term" else "New"
        )

        enriched = calculate_series(
            bars,
            trend_cloud_factor=7.0 if active_filters["trend_cloud_period"] == "Long term" else 4.0,
        )
        lifecycle = TradeLifecycle(instrument_tag=self._instrument_tag(key))
        try:
            from services.instrument_registry import instrument_registry
            registry_meta = instrument_registry.get(key) or {}
        except Exception:
            registry_meta = {}
        instrument_meta = {**registry_meta, **(instrument_meta if isinstance(instrument_meta, dict) else {})}
        signals: list[dict[str, Any]] = []
        for index in range(1, len(enriched)):
            current, previous = enriched[index], enriched[index - 1]
            signal = detect_signal(current, previous, active_filters)
            events = lifecycle.on_bar(current, signal)
            for event in events:
                if event.get("event_type") == "ENTRY":
                    event.update({
                        "instrument": key,
                        "contract": instrument_meta.get("underlying") or instrument_meta.get("underlying_symbol") or instrument_meta.get("trading_symbol") or self._contract_name(key),
                        "expiry": instrument_meta.get("expiry") or self._expiry_from_key(key),
                        "trading_symbol": instrument_meta.get("trading_symbol") or key,
                        "signal_no": event.get("signal_seq"),
                        "time": self._format_ist(event.get("timestamp")),
                        "timestamp_iso": event.get("timestamp"),
                        "price": event.get("entry_price"),
                        "entry": event.get("entry_price"),
                        "macd_histogram": current.get("macd_hist"),
                        "rsi": current.get("rsi"),
                        "ema150": current.get("ema150"),
                        "ema250": current.get("ema250"),
                        "hma55": current.get("hma55"),
                        "adx": current.get("adx"),
                        "trend": current.get("trend_state"),
                        "supertrend": current.get("supertrend"),
                        "atr14": current.get("atr14"),
                        "maintrend": current.get("maintrend"),
                        "trend_cloud": current.get("trend_cloud"),
                    })
                else:
                    event["instrument"] = key
                signals.append(event)

        # Compact chart payload; raw OHLC and all metrics stay available for analysis.
        with self._lock:
            self._bars[key] = enriched
            self._signals[key] = signals[-MAX_SIGNALS:]
            self._filters[key] = active_filters
        latest = enriched[-1]
        return {
            "status": "ok",
            "instrument_key": key,
            "timeframe": "1m",
            "count": len(enriched),
            "candles": enriched[-1500:],
            "pivots": calculate_pivots(bars),
            "signals": signals[-MAX_SIGNALS:],
            "active_trade": lifecycle.snapshot().get("active_trade"),
            "indicators": {
                name: latest.get(name) for name in (
                    "rsi", "ema150", "ema250", "ema200", "hma55",
                    "macd_hist", "adx", "atr14", "supertrend",
                    "maintrend", "trend_state", "trend_cloud",
                )
            },
            "filters": active_filters,
            "last_candle": latest.get("timestamp"),
            "signal_mode": "completed_candle_close",
            "execution": "disabled",
        }

    def signals(self, instrument_key: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._signals.get(instrument_key, []))[-max(1, min(limit, MAX_SIGNALS)):][::-1]

    @staticmethod
    def _instrument_tag(key: str) -> str:
        return "".join(ch if ch.isalnum() else "_" for ch in key.split("|")[-1])[:48] or "INSTRUMENT"

    @staticmethod
    def _contract_name(key: str) -> str:
        suffix = key.split("|")[-1]
        return suffix.split()[0] if suffix else "INDEX"

    @staticmethod
    def _expiry_from_key(key: str) -> str | None:
        return None

    @staticmethod
    def _format_ist(value: Any) -> str:
        dt = parse_time(value)
        return dt.strftime("%d-%b-%Y %I:%M:%S %p IST") if dt else str(value or "")


pro_chart_engine = ProChartEngine()
