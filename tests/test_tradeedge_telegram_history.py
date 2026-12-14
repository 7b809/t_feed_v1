from services.tradeedge.telegram_history import format_signal_history_messages


def _signal(number, instrument, symbol):
    return {
        "event_type": "ENTRY",
        "signal": "SELL",
        "instrument_key": instrument,
        "trading_symbol": symbol,
        "timestamp": "2026-12-14T10:48:00+05:30",
        "trade_id": f"trade-{number}",
        "signal_seq": number,
        "price": 25884.65,
        "entry_price": 25884.65,
        "initial_sl": 25911.50,
        "tp1": 25857.80,
        "tp2": 25830.94,
        "tp3": 25804.09,
        "rsi": 34.02,
        "ema150": 25909.22,
        "ema250": 25889.82,
        "hma55": 25906.13,
        "macd_hist": -3.32,
        "adx": 17.69,
        "trend_state": 1,
    }


def test_signal_history_includes_index_and_option_contracts():
    messages = format_signal_history_messages([
        _signal(2, "NSE_INDEX|Nifty 50", "NIFTY 50"),
        _signal(1, "NSE_FO|12345", "NIFTY 26000 CE"),
    ])
    assert len(messages) == 1
    assert "NIFTY 50" in messages[0]
    assert "NIFTY 26000 CE" in messages[0]
    assert "Initial SL" in messages[0]
    assert "MACD histogram" in messages[0]
    assert "1m · Confirmed candle close · Signal only" in messages[0]


def test_signal_history_is_split_into_telegram_safe_messages():
    signals = [_signal(i, "NSE_FO|12345", f"NIFTY {i} CE") for i in range(1, 9)]
    messages = format_signal_history_messages(signals, max_length=1800)
    assert len(messages) > 1
    assert all(len(message) <= 1800 for message in messages)


def test_empty_signal_history_returns_no_messages():
    assert format_signal_history_messages([]) == []
