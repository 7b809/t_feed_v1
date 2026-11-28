from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from services.time_window_supertrend_service import (
    _is_completed,
    _normalise_candles,
    _parse_timestamp,
    _signal_id,
    calculate_supertrend,
    TimeWindowSupertrendService,
)

IST = ZoneInfo("Asia/Kolkata")


def test_normalise_candles_sorts_and_deduplicates():
    rows = [
        ["2026-11-27T15:01:00+05:30", 101, 103, 100, 102, 10, 0],
        ["2026-11-27T15:00:00+05:30", 100, 102, 99, 101, 9, 0],
        ["2026-11-27T15:01:00+05:30", 101, 104, 100, 103, 11, 0],
    ]
    candles = _normalise_candles(rows)
    assert len(candles) == 2
    assert candles[0]["close"] == 101
    assert candles[1]["close"] == 103


def test_completed_candle_grace_excludes_partial_bar():
    candle = {"timestamp": "2026-11-27T15:00:00+05:30"}
    assert _is_completed(candle, 1, datetime(2026, 11, 27, 15, 1, 10, tzinfo=IST))
    assert not _is_completed(candle, 1, datetime(2026, 11, 27, 15, 0, 59, tzinfo=IST))


def test_signal_id_is_stable_and_interval_specific():
    signal_time = datetime(2026, 11, 27, 15, 5, tzinfo=IST)
    first = _signal_id("NSE_FO|123", "5m", signal_time, "BUY")
    assert first == _signal_id("NSE_FO|123", "5m", signal_time, "BUY")
    assert first != _signal_id("NSE_FO|123", "1m", signal_time, "BUY")


def test_supertrend_returns_one_trend_per_candle_after_minimum_history():
    candles = []
    price = 100.0
    for index in range(30):
        price += 0.5 if index < 20 else -1.0
        candles.append({
            "timestamp": (datetime(2026, 11, 27, 9, 15, tzinfo=IST) + timedelta(minutes=index)).isoformat(),
            "open": price,
            "high": price + 0.6,
            "low": price - 0.6,
            "close": price,
        })
    trends = calculate_supertrend(candles, period=10, multiplier=3.0, use_atr=True)
    assert trends is not None
    assert len(trends) == len(candles)
    assert set(trends).issubset({-1, 1})



def test_supertrend_detects_a_bearish_trend_flip():
    candles = []
    for index in range(12):
        price = 100.0 if index < 11 else 90.0
        candles.append({
            "timestamp": (datetime(2026, 11, 27, 9, 15, tzinfo=IST) + timedelta(minutes=index)).isoformat(),
            "open": price,
            "high": price + 0.5,
            "low": price - 0.5,
            "close": price,
        })
    trends = calculate_supertrend(candles, period=10, multiplier=3.0, use_atr=True)
    assert trends is not None
    assert trends[-2] == 1
    assert trends[-1] == -1


def test_notification_messages_include_both_chart_links_and_split_detail(monkeypatch, tmp_path):
    import services.time_window_supertrend_service as module

    monkeypatch.setattr(
        module,
        "format_option_chart_links",
        lambda isolated, opposite: [
            '<a href="https://example.test/isolated">Isolated instrument chart</a>',
            '<a href="https://example.test/opposite">Opposite instrument chart</a>',
        ],
    )
    service = TimeWindowSupertrendService(root=str(tmp_path))
    record = {
        "instrument_key": "NSE_FO|123",
        "trading_symbol": "NIFTY TEST CE",
        "leg_role": "isolated",
        "interval": "1m",
        "signal": "BUY",
        "signal_time_ist": "2026-11-27T15:01:00+05:30",
        "close_price": 125.5,
        "detected_at_ist": "2026-11-27T15:01:10+05:30",
        "signal_id": "abc123",
        "instruments": {
            "isolated": {"instrument_key": "NSE_FO|123"},
            "opposite": {"instrument_key": "NSE_FO|456"},
        },
    }
    group_message, private_message = service._make_notifications(record)
    assert "Isolated instrument chart" in group_message
    assert "Opposite instrument chart" in group_message
    assert "NSE_FO|123" in group_message
    assert "NSE_FO|456" in group_message
    assert "125.50" not in group_message
    assert "125.50" in private_message
    assert "Isolated instrument chart" in private_message
    assert "Opposite instrument chart" in private_message

def test_signal_persistence_is_idempotent(tmp_path):
    from datetime import date
    import json

    service = TimeWindowSupertrendService(root=str(tmp_path))
    day_root = service._day_root(date(2026, 11, 27))
    state = service._load_state(day_root)
    record = {
        "signal_id": "stable-signal-id",
        "interval": "1m",
        "trade_date_ist": "2026-11-27",
        "signal": "BUY",
    }
    assert service._persist_signal(day_root, state, record) is True
    assert service._persist_signal(day_root, state, record) is False

    index = json.loads((day_root / "signals.json").read_text(encoding="utf-8"))
    saved = day_root / "signals" / "1m" / "stable-signal-id.json"
    assert len(index["signals"]) == 1
    assert json.loads(saved.read_text(encoding="utf-8"))["signal_id"] == "stable-signal-id"

def test_normalise_candles_discards_non_finite_ohlc():
    rows = [
        ["2026-11-27T15:00:00+05:30", 100, 101, 99, 100, 1, 0],
        ["2026-11-27T15:01:00+05:30", 100, float("nan"), 99, 100, 1, 0],
    ]
    candles = _normalise_candles(rows)
    assert len(candles) == 1
    assert candles[0]["close"] == 100

def test_telegram_destinations_are_independent_and_shared_id_is_group_safe(monkeypatch):
    import services.isolation_telegram_service as telegram

    calls = []
    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_ENABLED", True)
    monkeypatch.setattr(telegram, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_CHAT_ID", "-100123")
    monkeypatch.setattr(telegram, "TELEGRAM_CHAT_ID", "-100123")
    monkeypatch.setattr(
        telegram,
        "_post_html",
        lambda chat_id, message, label: calls.append((chat_id, message, label)) or True,
    )

    result = telegram.send_isolation_notification_results("group-safe", "private-detail")
    assert result == {"group": True, "private": True}
    assert len(calls) == 1
    assert calls[0][1] == "group-safe"


def test_telegram_private_retry_does_not_resend_successful_group(monkeypatch):
    import services.isolation_telegram_service as telegram

    calls = []
    outcomes = {"group": True, "private": False}
    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_ENABLED", True)
    monkeypatch.setattr(telegram, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_CHAT_ID", "-100group")
    monkeypatch.setattr(telegram, "TELEGRAM_CHAT_ID", "private")
    monkeypatch.setattr(
        telegram,
        "_post_html",
        lambda chat_id, message, label: calls.append((chat_id, label)) or (
            chat_id == "-100group"
        ),
    )

    first = telegram.send_isolation_notification_results("group", "private")
    assert first == {"group": True, "private": False}
    second = telegram.send_isolation_notification_results(
        "group", "private", send_group=False, send_private=True
    )
    assert second == {"group": True, "private": False}
    assert calls == [
        ("-100group", "time-window-group"),
        ("private", "time-window-private"),
        ("private", "time-window-private"),
    ]

def test_telegram_disabled_destinations_are_reported_as_skipped(monkeypatch):
    import services.isolation_telegram_service as telegram

    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_ENABLED", False)
    monkeypatch.setattr(telegram, "TELEGRAM_ENABLED", False)
    result = telegram.send_isolation_notification_results("group", "private")
    assert result == {"group": None, "private": None}



def test_final_summary_reports_no_window_signal_and_latest_daily_signal_price(monkeypatch, tmp_path):
    import services.time_window_supertrend_service as module

    monkeypatch.setattr(
        module,
        "format_option_chart_links",
        lambda isolated, opposite: [],
    )
    service = TimeWindowSupertrendService(root=str(tmp_path))
    now = datetime(2026, 11, 27, 15, 38, 10, tzinfo=IST)
    window_start = datetime(2026, 11, 27, 15, 0, tzinfo=IST)
    window_end = datetime(2026, 11, 27, 15, 38, tzinfo=IST)
    latest = {
        "signal_id": "daily-last",
        "signal": "SELL",
        "leg_role": "opposite",
        "trading_symbol": "NIFTY TEST PE",
        "instrument_key": "NSE_FO|456",
        "signal_time_ist": "2026-11-27T14:52:00+05:30",
        "close_price": 87.65,
        "instruments": {
            "isolated": {"trading_symbol": "NIFTY TEST CE"},
            "opposite": {"trading_symbol": "NIFTY TEST PE"},
        },
    }
    state = {"signals": [], "latest_daily_signal": latest}

    summary = service._prepare_final_summary(state, now, window_start, window_end)
    group_message, private_message = service._make_final_summary_notifications(summary)

    assert summary["signal_count"] == 0
    assert "No Supertrend signal was generated in this window." in group_message
    assert "Overall day — last signal" in group_message
    assert "14:52:00" in group_message
    assert "87.65" not in group_message
    assert "87.65" in private_message
    assert "NIFTY TEST PE" in private_message


def test_final_summary_lists_all_window_signals_and_hides_prices_from_group(monkeypatch, tmp_path):
    import services.time_window_supertrend_service as module

    monkeypatch.setattr(
        module,
        "format_option_chart_links",
        lambda isolated, opposite: [],
    )
    service = TimeWindowSupertrendService(root=str(tmp_path))
    now = datetime(2026, 11, 27, 15, 38, 10, tzinfo=IST)
    start = datetime(2026, 11, 27, 15, 0, tzinfo=IST)
    end = datetime(2026, 11, 27, 15, 38, tzinfo=IST)
    signal = {
        "signal_id": "window-signal",
        "signal": "BUY",
        "leg_role": "isolated",
        "trading_symbol": "NIFTY TEST CE",
        "instrument_key": "NSE_FO|123",
        "signal_time_ist": "2026-11-27T15:12:00+05:30",
        "close_price": 123.45,
    }
    state = {"signals": [signal], "latest_daily_signal": signal}

    summary = service._prepare_final_summary(state, now, start, end)
    group_message, private_message = service._make_final_summary_notifications(summary)

    assert summary["signal_count"] == 1
    assert "BUY" in group_message
    assert "15:12:00" in group_message
    assert "123.45" not in group_message
    assert "123.45" in private_message


def test_final_summary_is_frozen_and_not_duplicated(tmp_path):
    service = TimeWindowSupertrendService(root=str(tmp_path))
    now = datetime(2026, 11, 27, 15, 38, 10, tzinfo=IST)
    start = datetime(2026, 11, 27, 15, 0, tzinfo=IST)
    end = datetime(2026, 11, 27, 15, 38, tzinfo=IST)
    state = {"signals": [], "latest_daily_signal": None}

    first = service._prepare_final_summary(state, now, start, end)
    state["signals"].append({"signal_id": "late", "signal_time_ist": "2026-11-27T15:20:00+05:30"})
    second = service._prepare_final_summary(
        state, now + timedelta(minutes=1), start, end
    )

    assert first is second
    assert second["signal_count"] == 0
