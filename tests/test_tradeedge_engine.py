from services.tradeedge.strategy import MinuteCandleBuilder, TradeLifecycle, detect_signal


def test_first_partial_minute_is_skipped_then_complete_minute_emits():
    builder = MinuteCandleBuilder()
    assert builder.update("2026-12-14T09:15:20+05:30", 100) is None
    assert builder.update("2026-12-14T09:16:00+05:30", 101) is None
    assert builder.update("2026-12-14T09:16:30+05:30", 102) is None
    closed = builder.update("2026-12-14T09:17:00+05:30", 103)
    assert closed["timestamp"] == "2026-12-14T09:16:00+05:30"
    assert (closed["open"], closed["high"], closed["low"], closed["close"]) == (101, 102, 101, 102)


def test_confirmed_supertrend_cross_generates_strong_buy():
    previous = {"close": 99, "supertrend": 100}
    current = {"close": 101, "supertrend": 100, "trend_state": 1,
               "timestamp": "2026-12-14T09:16:00+05:30"}
    assert detect_signal(current, previous, {})["signal"] == "STRONG_BUY"


def test_no_signal_without_close_cross():
    assert detect_signal({"close": 102, "supertrend": 100},
                          {"close": 101, "supertrend": 100}, {}) is None


def test_optional_ema_filter_blocks_buy_below_ema():
    current = {"close": 101, "supertrend": 100, "ema200": 102,
               "trend_state": 1, "timestamp": "2026-12-14T09:16:00+05:30"}
    previous = {"close": 99, "supertrend": 100}
    assert detect_signal(current, previous, {"strong_signals_only": True}) is None


def test_trade_entry_targets_and_stop_lifecycle():
    manager = TradeLifecycle()
    stamp = "2026-12-14T09:16:00+05:30"
    bar = {"timestamp": stamp, "close": 100, "high": 100, "low": 100, "atr14": 2}
    signal = {"timestamp": stamp, "price": 100, "side": "LONG", "signal": "BUY"}
    entry = manager.on_bar(bar, signal)
    assert entry[0]["event_type"] == "ENTRY"
    assert manager.snapshot()["active_trade"]["initial_sl"] == 95.6
    targets = manager.on_bar({"timestamp": "2026-12-14T09:17:00+05:30", "high": 114, "low": 99}, None)
    assert [e["event_type"] for e in targets] == ["TP1", "TP2", "TP3"]
    assert manager.snapshot()["active_trade"]["is_open"] is True
    stop = manager.on_bar({"timestamp": "2026-12-14T09:18:00+05:30", "high": 100, "low": 95}, None)
    assert stop[0]["event_type"] == "SL"
    assert manager.snapshot()["active_trade"]["is_open"] is False


def test_idempotency_key_is_stable_and_event_specific():
    def key(instrument, event):
        return f"{instrument}|1m|{event['timestamp']}|{event['trade_id']}|{event['event_type']}"
    event = {"timestamp": "2026-12-14T09:16:00+05:30", "trade_id": "trade-1", "event_type": "ENTRY"}
    assert key("NSE_INDEX|Nifty 50", event) == key("NSE_INDEX|Nifty 50", dict(event))
    assert key("NSE_INDEX|Nifty 50", event) != key("NSE_INDEX|Nifty 50", {**event, "event_type": "TP1"})


def test_historical_rebuild_indicator_warmup_smoke():
    from services.tradeedge.indicator_calculator import calculate_series
    bars = []
    for i in range(600):
        close = 25000 + i * 0.1
        bars.append({"timestamp": f"2026-12-01T09:{15 + (i % 60):02d}:00+05:30",
                     "open": close, "high": close + 1, "low": close - 1,
                     "close": close, "volume": 1000})
    assert len(calculate_series(bars)) == 600



def test_tradeedge_start_is_blocked_outside_market_session(monkeypatch):
    from core import config
    from services.tradeedge.engine import TradeEdgeEngine

    monkeypatch.setattr(config, "TRADEEDGE_ENABLED", True)
    engine = TradeEdgeEngine()
    monkeypatch.setattr(engine, "in_session", lambda _dt: False)

    assert engine.start() is False
    assert engine.status_value == "outside_market_hours"
    assert engine.repo.client is None


def test_tradeedge_session_clock_gate_runs_before_holiday_lookup(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from services.tradeedge.engine import TradeEdgeEngine

    engine = TradeEdgeEngine()
    calls = []
    monkeypatch.setattr(engine, "trading_day", lambda day: calls.append(day) or True)

    before_open = datetime(2026, 12, 14, 8, 59, tzinfo=ZoneInfo("Asia/Kolkata"))
    at_open = datetime(2026, 12, 14, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    at_close = datetime(2026, 12, 14, 15, 30, tzinfo=ZoneInfo("Asia/Kolkata"))

    assert engine.in_session(before_open) is False
    assert engine.in_session(at_open) is True
    assert engine.in_session(at_close) is False
    assert calls == [at_open.date()]
