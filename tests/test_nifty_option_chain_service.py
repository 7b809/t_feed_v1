from datetime import date
from types import SimpleNamespace
from pathlib import Path

from app.services.nifty_option_chain_service import NiftyOptionChainService, normalize_symbol_filename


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
