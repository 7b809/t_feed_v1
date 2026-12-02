from datetime import datetime as real_datetime

import pytest

from core.instrument_search_service import (
    InstrumentSearchError,
    InstrumentSearchService,
    _expiry_matches,
    _is_nifty_underlying,
)


def _fixed_datetime(monkeypatch, year, month, day):
    class FixedDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(year, month, day, 9, 0, tzinfo=tz)
    monkeypatch.setattr("core.instrument_search_service.datetime", FixedDateTime)


def test_nearest_nifty_expiry_is_tuesday_for_2026_12_02(monkeypatch):
    _fixed_datetime(monkeypatch, 2026, 12, 2)
    monkeypatch.setattr("core.instrument_search_service.NSE_TRADING_HOLIDAYS", [])
    assert InstrumentSearchService("token")._expiry_candidates() == ["2026-12-08"]


def test_tuesday_holiday_moves_expiry_to_previous_trading_day(monkeypatch):
    _fixed_datetime(monkeypatch, 2026, 10, 19)
    monkeypatch.setattr(
        "core.instrument_search_service.NSE_TRADING_HOLIDAYS", ["2026-10-20"]
    )
    assert InstrumentSearchService("token")._expiry_candidates() == ["2026-10-19"]


def test_tuesday_holiday_on_current_date_skips_past_adjusted_expiry(monkeypatch):
    _fixed_datetime(monkeypatch, 2026, 10, 20)
    monkeypatch.setattr(
        "core.instrument_search_service.NSE_TRADING_HOLIDAYS", ["2026-10-20"]
    )
    assert InstrumentSearchService("token")._expiry_candidates() == ["2026-10-27"]


def test_contract_search_does_not_fall_back_to_monthly_expiry(monkeypatch):
    _fixed_datetime(monkeypatch, 2026, 12, 2)
    monkeypatch.setattr("core.instrument_search_service.NSE_TRADING_HOLIDAYS", [])
    service = InstrumentSearchService("token")
    service._do_request = lambda params: [{
        "instrument_key": "NSE_FO|monthly",
        "name": "NIFTY",
        "instrument_type": "PE",
        "strike_price": 25650,
        "expiry": "2026-12-29",
    }]
    with pytest.raises(InstrumentSearchError, match="Later expiries are deliberately not searched"):
        service.search_nifty_option_at_strike(25665.95, "PE", strike=25650)


def test_contract_validation_requires_exact_expiry_and_nifty_underlying():
    assert _expiry_matches("2026-12-08", "2026-12-08")
    assert not _expiry_matches("2026-12-29", "2026-12-08")
    assert _is_nifty_underlying({"name": "NIFTY"})
    assert not _is_nifty_underlying({"name": "NIFTY BANK"})
