from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import pytest
from app.utils.time_utils import is_market_candle, is_market_open, market_open_plus_minutes, market_session, seconds_until_market_open

CFG = SimpleNamespace(market_timezone="Asia/Kolkata", market_start_time="09:15", market_end_time="15:30")

def dt(hour, minute, second=0):
    return datetime(2026, 12, 16, hour, minute, second, tzinfo=ZoneInfo("Asia/Kolkata"))

def test_market_open_inclusive_close_exclusive():
    assert not is_market_open(dt(9, 14, 59), CFG)
    assert is_market_open(dt(9, 15), CFG)
    assert is_market_open(dt(15, 29, 59), CFG)
    assert not is_market_open(dt(15, 30), CFG)

def test_candle_must_fit_entire_market_session():
    assert not is_market_candle(dt(9, 14), 1, CFG)
    assert is_market_candle(dt(9, 15), 1, CFG)
    assert is_market_candle(dt(15, 29), 1, CFG)
    assert not is_market_candle(dt(15, 30), 1, CFG)
    assert is_market_candle(dt(15, 15), 15, CFG)
    assert not is_market_candle(dt(15, 16), 15, CFG)

def test_option_chain_selection_after_first_completed_minute():
    assert market_open_plus_minutes(CFG, 1).isoformat() == "09:16:00"

def test_seconds_until_next_open():
    assert seconds_until_market_open(dt(9, 0), CFG) == 900
    assert seconds_until_market_open(dt(16, 0), CFG) == 62100

def test_market_clock_requires_hh_mm():
    bad = SimpleNamespace(market_timezone="Asia/Kolkata", market_start_time="09:15:30", market_end_time="15:30")
    with pytest.raises(ValueError):
        market_session(bad)


def test_weekends_are_outside_market_session_and_next_open_skips_them():
    saturday = datetime(2026, 12, 19, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert not is_market_open(saturday, CFG)
    monday_open = datetime(2026, 12, 21, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert seconds_until_market_open(saturday, CFG) == (monday_open - saturday).total_seconds()
