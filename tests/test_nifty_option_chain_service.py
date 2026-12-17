from datetime import date, datetime
from types import SimpleNamespace
from pathlib import Path

from zoneinfo import ZoneInfo

from app.services.nifty_option_chain_service import (
    NiftyOptionChainService, normalize_symbol_filename, _nifty_reference_candle,
    _option_signal_payloads,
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
    config = SimpleNamespace(option_chain_range_points=1000, xm_tradeedgepro_state_path=Path("."), supertrend_state_path=Path("."))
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



def test_option_chain_writes_only_xm_signals_and_separate_supertrend_signals():
    day = date(2026, 12, 17)
    instrument = {
        "instrument_key": "NSE_FO|58621",
        "trading_symbol": "NIFTY 25600 PE 22 DEC 26",
        "weekly": True,
        "segment": "NSE_FO",
        "name": "NIFTY",
        "exchange": "NSE",
        "expiry_date": "2026-12-22",
        "instrument_type": "PE",
        "asset_symbol": "NIFTY",
        "underlying_symbol": "NIFTY",
        "asset_key": "NSE_INDEX|Nifty 50",
        "underlying_key": "NSE_INDEX|Nifty 50",
        "strike_price": 25600.0,
        "lot_size": 65,
        "minimum_lot": 65,
        "freeze_quantity": 1755.0,
        "exchange_token": "58621",
        "tick_size": 5.0,
        "qty_multiplier": 1.0,
    }
    xm_signals = [{"signal": "BUY", "trade_id": "NIFTY_25600_PE_58621_LONG_1"}]
    st_1m = [{"signal": "buy", "confirmed_time": "2026-12-17T09:16:00+05:30"}]
    st_15m = [{"signal": "sell", "confirmed_time": "2026-12-17T09:30:00+05:30"}]

    xm_payload, supertrend_payload = _option_signal_payloads(
        instrument, day, xm_signals, st_1m, st_15m
    )

    assert set(xm_payload) == {"date", "instrument", "xm_tradeedgepro"}
    assert xm_payload["xm_tradeedgepro"]["signals"] == xm_signals
    assert "candles" not in xm_payload
    assert "supertrend" not in xm_payload
    assert "calculation" not in xm_payload
    assert set(supertrend_payload) == {"date", "instrument", "supertrend"}
    assert supertrend_payload["supertrend"]["1minute"]["signals"] == st_1m
    assert supertrend_payload["supertrend"]["15minute"]["signals"] == st_15m
    assert "candles" not in supertrend_payload
    assert "xm_tradeedgepro" not in supertrend_payload
    assert xm_payload["instrument"] == supertrend_payload["instrument"]
    assert xm_payload["instrument"]["instrument_key"] == "NSE_FO|58621"
    assert xm_payload["instrument"]["expiry"] == "2026-12-22"



def test_option_chain_api_calls_are_globally_paced(monkeypatch):
    from app.services import nifty_option_chain_service as module

    clock = [100.0]
    waits = []

    class FakeEvent:
        def wait(self, delay):
            waits.append(delay)
            clock[0] += delay

    monkeypatch.setattr(module.monotonic_time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.threading, "Event", FakeEvent)

    config = SimpleNamespace(
        option_chain_max_workers=5,
        option_chain_api_min_interval_seconds=0.1,
        refresh_retries=3,
        retry_backoff_seconds=0,
        xm_tradeedgepro_state_path=Path("."),
        supertrend_state_path=Path("."),
    )
    service = NiftyOptionChainService(config, FakeInstrumentStore([]), None)

    assert service._api(lambda: "first") == "first"
    assert service._api(lambda: "second") == "second"
    assert service._api(lambda: "third") == "third"

    assert len(waits) == 2
    assert all(delay >= 0.099 for delay in waits)


def test_option_chain_api_retries_after_failure_with_rate_gate(monkeypatch):
    from app.services import nifty_option_chain_service as module

    config = SimpleNamespace(
        option_chain_max_workers=5,
        option_chain_api_min_interval_seconds=0,
        refresh_retries=2,
        retry_backoff_seconds=0,
        xm_tradeedgepro_state_path=Path("."),
        supertrend_state_path=Path("."),
    )
    service = NiftyOptionChainService(config, FakeInstrumentStore([]), None)
    attempts = [0]

    def flaky_request():
        attempts[0] += 1
        if attempts[0] == 1:
            raise RuntimeError("temporary API failure")
        return "recovered"

    assert service._api(flaky_request) == "recovered"
    assert attempts[0] == 2
