from datetime import datetime
from zoneinfo import ZoneInfo

from services.option_chain_analysis_service import (
    _compare, _details, configured_instruments, is_analysis_window,
)


def test_nifty_is_mandatory(monkeypatch):
    monkeypatch.setattr(
        "services.option_chain_analysis_service.OPTION_CHAIN_ANALYSIS_INSTRUMENTS",
        ["NSE_INDEX|Nifty Bank"],
    )
    assert configured_instruments() == ["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank"]


def test_per_instrument_folder_names():
    assert _details("NSE_INDEX|Nifty 50")[1] == "nifty"
    assert _details("NSE_INDEX|Nifty Bank")[1] == "banknifty"


def test_weekday_session_window():
    tz = ZoneInfo("Asia/Kolkata")
    assert is_analysis_window(datetime(2026, 12, 7, 9, 0, tzinfo=tz))
    assert is_analysis_window(datetime(2026, 12, 7, 15, 40, tzinfo=tz))
    assert not is_analysis_window(datetime(2026, 12, 7, 8, 59, tzinfo=tz))
    assert not is_analysis_window(datetime(2026, 12, 7, 15, 41, tzinfo=tz))
    assert not is_analysis_window(datetime(2026, 12, 5, 10, 0, tzinfo=tz))


def test_level_comparison_detects_new_strengthening_and_removed():
    current = [
        {"strike": 25000, "level_type": "SUPPORT", "score": .9},
        {"strike": 25100, "level_type": "SUPPORT", "score": .8},
    ]
    previous = [
        {"strike": 25000, "level_type": "SUPPORT", "score": .7},
        {"strike": 24900, "level_type": "SUPPORT", "score": .8},
    ]
    changes = _compare(current, previous)
    assert {item["change"] for item in changes} == {
        "NEW", "STRENGTHENING", "NO_LONGER_TOP_LEVEL"
    }
