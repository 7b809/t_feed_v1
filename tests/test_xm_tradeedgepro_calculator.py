"""Tests for XM-TradeEdgePro Pine-compatible calculations and confirmed feed candles."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.xm_tradeedgepro_calculator import calculate_tradeedge_signals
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
            "volume": 1000,
        })
    return candles


def test_tradeedge_signals_keep_reference_payload_fields_across_sessions():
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
        "macd_histogram", "adx", "trend", "vp_poc", "vp_vah", "vp_val",
    }
    assert required.issubset(signals[0])
    assert signals[0]["contract"] == "NIFTY"
    assert all(item["signal"] in {"BUY", "SELL"} for item in signals)
    assert all(item["side"] == ("LONG" if item["signal"] == "BUY" else "SHORT") for item in signals)
    assert all(item["vp_poc"] is not None and item["vp_vah"] is not None and item["vp_val"] is not None for item in signals)
    assert all(item["vp_val"] <= item["vp_poc"] <= item["vp_vah"] for item in signals)
    assert state["volume_profile_method"] == "session_range_volume_70pct"
    assert state["candle_count"] == 800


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



def test_session_volume_profile_uses_only_supplied_candles_and_70_percent_value_area():
    import pandas as pd
    from app.services.xm_tradeedgepro_calculator import session_volume_profile

    candles = pd.DataFrame([
        {"low": 100.00, "high": 100.10, "volume": 1000},
        {"low": 100.05, "high": 100.15, "volume": 500},
    ])
    profile = session_volume_profile(candles, tick_size=0.05, value_area_fraction=0.70)

    assert profile["vp_poc"] in {100.075, 100.125}
    assert profile["vp_val"] <= profile["vp_poc"] <= profile["vp_vah"]
    assert profile["vp_vah"] - profile["vp_val"] <= 0.20


def test_session_volume_profile_returns_nulls_without_volume():
    import pandas as pd
    from app.services.xm_tradeedgepro_calculator import session_volume_profile

    profile = session_volume_profile(
        pd.DataFrame([{"low": 100.0, "high": 100.1, "volume": 0}])
    )
    assert profile == {"vp_poc": None, "vp_vah": None, "vp_val": None}
