"""Tests for XM-TradeEdgePro Pine-compatible calculations and confirmed feed candles."""
from datetime import date, datetime, timedelta
import math
from zoneinfo import ZoneInfo

from app.services.xm_tradeedgepro_calculator import (
    _round_entry_to_ten,
    calculate_tradeedge_signals,
)
from app.services.xm_tradeedgepro_feed_service import XmTradeEdgeProFeedService

IST = ZoneInfo("Asia/Kolkata")


def _synthetic_candles(start: datetime, count: int, offset: int = 0):
    candles = []
    for index in range(count):
        point = index + offset
        close = 100.0 + point * 0.012 + 7.0 * __import__("math").sin(point * 0.09)
        candles.append({
            "timestamp": (start + timedelta(minutes=index)).isoformat(),
            "open": close - 0.08,
            "high": close + 0.55,
            "low": close - 0.55,
            "close": close,
            "volume": 0,
        })
    return candles


def test_tradeedge_signals_keep_indicator_payload_across_sessions_without_volume_profile():
    today = date(2026, 12, 14)
    yesterday_start = datetime(2026, 12, 13, 9, 15, tzinfo=IST)
    today_start = datetime(2026, 12, 14, 9, 15, tzinfo=IST)
    candles = (
        _synthetic_candles(yesterday_start, 300)
        + _synthetic_candles(today_start, 500, offset=300)
    )
    meta = {
        "underlying": "NIFTY",
        "canonical": "NIFTY",
        "trading_symbol": "NIFTY 25650 CE 15 DEC 26",
        "strike_type": "CE",
        "strike_price": 25650,
        "expiry": "2026-12-15",
    }

    signals, state = calculate_tradeedge_signals(
        candles, "NSE_FO|52791", meta, today
    )

    assert signals
    for item in signals:
        expected_entry = (
            math.ceil(item["price"] / 10) * 10
            if item["signal"] in {"BUY", "STRONG BUY"}
            else math.floor(item["price"] / 10) * 10
        )
        assert item["entry"] == expected_entry
    assert all(item["instrument"] == "NSE_FO|52791" for item in signals)
    assert any(item["timestamp_iso"].startswith("2026-12-13") for item in signals)
    assert any(item["timestamp_iso"].startswith("2026-12-14") for item in signals)
    for session_date in {"2026-12-13", "2026-12-14"}:
        session_numbers = [
            item["signal_no"] for item in signals
            if item["timestamp_iso"].startswith(session_date)
        ]
        assert session_numbers == list(range(1, len(session_numbers) + 1))
    assert state["today_signal_count"] == sum(
        item["timestamp_iso"].startswith("2026-12-14") for item in signals
    )
    required = {
        "instrument", "contract", "expiry", "signal", "side", "trade_id",
        "signal_no", "time", "timestamp_iso", "price", "entry", "initial_sl",
        "tp1", "tp2", "tp3", "rsi", "ema150", "ema250", "hma55",
        "macd_histogram", "adx", "trend",
    }
    assert set(signals[0]) == required
    assert all(set(item) == required for item in signals)
    assert all(item["contract"] == "CE" for item in signals)
    assert all("_52791_" in item["trade_id"] for item in signals)

    # Same underlying and timestamp must still produce distinct option IDs.
    pe_meta = {
        **meta,
        "strike_type": "PE",
        "trading_symbol": "NIFTY 25650 PE 29 OCT 26",
    }
    pe_signals, _ = calculate_tradeedge_signals(
        candles, "NSE_FO|52792", pe_meta, today
    )
    assert pe_signals
    assert all(item["contract"] == "PE" for item in pe_signals)
    assert all("_52792_" in item["trade_id"] for item in pe_signals)
    assert {item["trade_id"] for item in signals}.isdisjoint(
        {item["trade_id"] for item in pe_signals}
    )
    assert all(item["signal"] in {"BUY", "SELL"} for item in signals)
    assert all(item["side"] == ("LONG" if item["signal"] == "BUY" else "SHORT") for item in signals)
    removed_volume_profile_fields = {"vp_poc", "vp_vah", "vp_val"}
    assert all(removed_volume_profile_fields.isdisjoint(item) for item in signals)
    assert not ({"volume_profile_method", "volume_profile_tick_size"} & state.keys())
    assert state["candle_count"] == 800



def test_index_signal_uses_global_contract_fields():
    today = date(2026, 12, 14)
    start = datetime(2026, 12, 14, 9, 15, tzinfo=IST)
    candles = _synthetic_candles(start, 500)
    meta = {
        "instrument_key": "NSE_INDEX|Nifty 50",
        "canonical": "NIFTY",
        "underlying": "NIFTY",
        "trading_symbol": "NIFTY",
        "strike_type": "INDEX",
        "expiry": None,
    }

    signals, _ = calculate_tradeedge_signals(
        candles, "NSE_INDEX|Nifty 50", meta, today
    )

    assert signals
    assert all(item["instrument"] == "NSE_INDEX|Nifty 50" for item in signals)
    assert all(item["contract"] == "INDEX" for item in signals)
    assert all(item["expiry"] is None for item in signals)
    assert all(item["trade_id"].startswith("NIFTY_") for item in signals)



def test_entry_rounding_uses_signal_direction_only():
    assert _round_entry_to_ten(25548.45, "BUY") == 25550.0
    assert _round_entry_to_ten(25548.45, "STRONG BUY") == 25550.0
    assert _round_entry_to_ten(25558.00, "SELL") == 25550.0
    assert _round_entry_to_ten(25558.00, "STRONG SELL") == 25550.0
    assert _round_entry_to_ten(25550.00, "BUY") == 25550.0
    assert _round_entry_to_ten(25550.00, "SELL") == 25550.0
    assert _round_entry_to_ten(25551.25, "BUY") == 25560.0
    assert _round_entry_to_ten(25549.75, "SELL") == 25540.0


def test_confirmed_candle_filter_excludes_forming_and_future_candles():
    now = datetime(2026, 12, 14, 10, 5, 30, tzinfo=IST)
    candles = [
        {"timestamp": "2026-12-14T10:03:00+05:30", "close": 100},
        {"timestamp": "2026-12-14T10:04:00+05:30", "close": 101},
        {"timestamp": "2026-12-14T10:05:00+05:30", "close": 102},
        {"timestamp": "2026-12-14T10:06:00+05:30", "close": 103},
    ]

    confirmed = XmTradeEdgeProFeedService._confirmed_candles(candles, now)

    assert [item["close"] for item in confirmed] == [100, 101]
