from datetime import date, datetime
from types import SimpleNamespace
from pathlib import Path

from zoneinfo import ZoneInfo

from app.services.nifty_option_chain_service import (
    NiftyOptionChainService, normalize_symbol_filename, _nifty_reference_candle,
)


class FakeInstrumentStore:
    def __init__(self, records):
        self.records = records

    def all(self):
        return {item["instrument_key"]: item for item in self.records}


def test_normalize_filename_uses_trading_symbol():
    assert normalize_symbol_filename("NIFTY 27350 CE 22 DEC 26", "NSE_FO|58861") == "NIFTY_27350_CE_22_DEC_26.json"


def test_selects_nearest_expiry_and_50_point_strikes():
    records = [
        {"instrument_key": "NSE_FO|1", "segment": "NSE_FO", "underlying_symbol": "NIFTY",
         "instrument_type": "CE", "expiry": "2026-12-22", "strike_price": 27350,
         "trading_symbol": "NIFTY 27350 CE 22 DEC 26"},
        {"instrument_key": "NSE_FO|2", "segment": "NSE_FO", "underlying_symbol": "NIFTY",
         "instrument_type": "PE", "expiry": "2026-12-29", "strike_price": 27350,
         "trading_symbol": "NIFTY 27350 PE 29 DEC 26"},
        {"instrument_key": "NSE_FO|3", "segment": "NSE_FO", "underlying_symbol": "NIFTY",
         "instrument_type": "CE", "expiry": "2026-12-22", "strike_price": 27325,
         "trading_symbol": "NIFTY 27325 CE 22 DEC 26"},
        {"instrument_key": "NSE_FO|4", "segment": "NSE_FO", "underlying_symbol": "BANKNIFTY",
         "instrument_type": "CE", "expiry": "2026-12-22", "strike_price": 27350,
         "trading_symbol": "BANKNIFTY 27350 CE 22 DEC 26"},
    ]
    config = SimpleNamespace(option_chain_range_points=1000, xm_tradeedgepro_state_path=Path('.'))
    service = NiftyOptionChainService(config, FakeInstrumentStore(records), None)
    expiry, selected, counts, low, high = service._select(27350, date(2026, 12, 16))
    assert expiry == date(2026, 12, 22)
    assert [item["instrument_key"] for item in selected] == ["NSE_FO|1"]
    assert counts["selected"] == 1


def _reference_config():
    return SimpleNamespace(
        market_timezone="Asia/Kolkata",
        market_start_time="09:15",
        market_end_time="15:30",
        option_chain_reference_candle_hour=9,
        option_chain_reference_candle_minute=15,
    )


def test_reference_selects_exact_0915_candle_not_latest_candle():
    day = date(2026, 12, 17)
    now = datetime(2026, 12, 17, 9, 17, 10, tzinfo=ZoneInfo("Asia/Kolkata"))
    rows = [
        {"timestamp": "2026-12-17T09:16:00+05:30", "close": 25610.0},
        {"timestamp": "2026-12-17T09:15:00+05:30", "close": 25600.0},
        {"timestamp": "2026-12-17T09:14:00+05:30", "close": 25590.0},
    ]
    candle = _nifty_reference_candle(rows, day, now, _reference_config())
    assert candle["timestamp"] == "2026-12-17T09:15:00+05:30"
    assert candle["close"] == 25600.0


def test_reference_rejects_missing_0915_candle_even_when_later_candle_exists():
    day = date(2026, 12, 17)
    now = datetime(2026, 12, 17, 9, 17, 10, tzinfo=ZoneInfo("Asia/Kolkata"))
    rows = [
        {"timestamp": "2026-12-17T09:16:00+05:30", "close": 25610.0},
        {"timestamp": "2026-12-17T09:14:00+05:30", "close": 25590.0},
    ]
    assert _nifty_reference_candle(rows, day, now, _reference_config()) is None


def test_reference_rejects_incomplete_and_previous_day_candles():
    day = date(2026, 12, 17)
    rows = [
        {"timestamp": "2026-12-17T09:15:00+05:30", "close": 25600.0},
        {"timestamp": "2026-12-16T09:15:00+05:30", "close": 25500.0},
    ]
    before_completion = datetime(2026, 12, 17, 9, 15, 59, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert _nifty_reference_candle(rows, day, before_completion, _reference_config()) is None
