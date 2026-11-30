from services.supertrend_service import (
    get_confirmed_supertrend_signals,
    get_last_confirmed_supertrend_signal,
  )


def _candle(timestamp, open_price, high, low, close):
    return {"timestamp": timestamp, "open": open_price, "high": high, "low": low, "close": close}


def test_supertrend_returns_most_recent_confirmed_trend_change():
    candles = [
        _candle("2026-11-30T09:15:00+05:30", 100, 101, 99, 100),
        _candle("2026-11-30T09:16:00+05:30", 100, 101, 99, 100),
        _candle("2026-11-30T09:17:00+05:30", 112, 115, 110, 114),
        _candle("2026-11-30T09:18:00+05:30", 100, 105, 90, 91),
        _candle("2026-11-30T09:19:00+05:30", 100, 120, 90, 119),
    ]
    result = get_last_confirmed_supertrend_signal(candles, atr_period=2, multiplier=1.0, source="hl2")
    assert result == {"signal_type": "BULLISH", "price": 119.0, "time": "2026-11-30T09:19:00+05:30"}


def test_supertrend_returns_three_null_fields_when_no_signal_exists():
    candles = [
        _candle(f"2026-11-30T09:{15 + i:02d}:00+05:30", 100, 101, 99, 100)
        for i in range(20)
    ]
    assert get_last_confirmed_supertrend_signal(candles) == {
        "signal_type": None, "price": None, "time": None
    }


def test_supertrend_history_returns_every_confirmed_transition_in_order():
    candles = [
        _candle("2026-11-30T09:15:00+05:30", 100, 101, 99, 100),
        _candle("2026-11-30T09:16:00+05:30", 100, 101, 99, 100),
        _candle("2026-11-30T09:17:00+05:30", 112, 115, 110, 114),
        _candle("2026-11-30T09:18:00+05:30", 100, 105, 90, 91),
        _candle("2026-11-30T09:19:00+05:30", 100, 120, 90, 119),
    ]
    history = get_confirmed_supertrend_signals(
        candles, atr_period=2, multiplier=1.0, source="hl2"
    )
    assert [item["signal_type"] for item in history] == ["BEARISH", "BULLISH"]
    assert history[0]["time"] == "2026-11-30T09:18:00+05:30"
    assert history[1] == get_last_confirmed_supertrend_signal(
        candles, atr_period=2, multiplier=1.0, source="hl2"
    )


def test_supertrend_history_is_empty_when_there_is_no_confirmed_transition():
    candles = [
        _candle(f"2026-11-30T09:{15 + i:02d}:00+05:30", 100, 101, 99, 100)
        for i in range(20)
    ]
    assert get_confirmed_supertrend_signals(candles) == []

