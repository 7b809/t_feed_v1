"""Validation tests for the XM-TradeEdgePro multi-instrument WebSocket protocol."""
import pytest

from app.api.xm_tradeedgepro import normalize_instruments


def test_normalize_instruments_keeps_direct_keys_and_deduplicates():
    result = normalize_instruments(
        [
            {"instrument_key": "NSE_FO|52800", "trading_symbol": "NIFTY 25750 CE"},
            {"instrument_key": "NSE_FO|52801", "trading_symbol": "NIFTY 25750 PE"},
            {"instrument_key": "NSE_FO|52800", "trading_symbol": "duplicate"},
        ],
        maximum=2,
    )

    assert result == [
        {"instrument_key": "NSE_FO|52800", "trading_symbol": "NIFTY 25750 CE"},
        {"instrument_key": "NSE_FO|52801", "trading_symbol": "NIFTY 25750 PE"},
    ]


def test_normalize_instruments_rejects_invalid_key():
    with pytest.raises(ValueError, match="instrument_key is invalid"):
        normalize_instruments([{"instrument_key": "52800"}], maximum=10)


def test_normalize_instruments_enforces_unique_connection_limit():
    with pytest.raises(ValueError, match="2 unique instruments"):
        normalize_instruments(
            [
                {"instrument_key": "NSE_FO|52800"},
                {"instrument_key": "NSE_FO|52801"},
                {"instrument_key": "NSE_FO|52802"},
            ],
            maximum=2,
        )


def test_normalize_instruments_requires_non_empty_array():
    with pytest.raises(ValueError, match="non-empty array"):
        normalize_instruments([], maximum=10)


def test_first_calculation_at_uses_configured_market_open():
    from datetime import datetime
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from app.services.websocket_readiness import first_calculation_at
    config = SimpleNamespace(
        market_timezone="Asia/Kolkata",
        market_start_time="09:15",
        market_end_time="15:30",
    )
    target = first_calculation_at(config, 1)
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    if now.weekday() < 5 and now.hour < 9:
        assert (target.hour, target.minute, target.second) == (9, 16, 10)


def test_countdown_payload_clamps_seconds_to_zero():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from app.services.websocket_readiness import countdown_payload
    target = datetime.now(ZoneInfo("Asia/Kolkata")) - timedelta(seconds=3)
    payload = countdown_payload(
        indicator="xm_tradeedgepro", instrument="NSE_FO|123",
        interval="1m", target=target, status="delayed",
    )
    assert payload["seconds_remaining"] == 0
    assert payload["status"] == "delayed"


def test_first_candle_target_respects_supertrend_interval():
    from datetime import date
    from types import SimpleNamespace
    from app.services.websocket_readiness import _first_candle_target
    config = SimpleNamespace(
        market_timezone="Asia/Kolkata",
        market_start_time="09:15",
        market_end_time="15:30",
    )
    target = _first_candle_target(config, 5, date(2026, 12, 18))
    assert (target.hour, target.minute, target.second) == (9, 20, 10)
