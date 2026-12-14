"""Tests for XM-TradeEdgePro advanced option-chain request helpers."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.services.xm_tradeedgepro_advanced_service import (
    OptionInstrumentRequestError,
    XmTradeEdgeProAdvancedService,
)

IST = ZoneInfo("Asia/Kolkata")


class _Catalog:
    def __init__(self, records):
        self.records = records

    def all(self):
        return self.records


class _Config:
    xm_tradeedgepro_option_cli_executable = "algoai"
    xm_tradeedgepro_option_cli_cwd = ""
    xm_tradeedgepro_option_cli_timeout_seconds = 10
    xm_tradeedgepro_max_batch_size = 100


def _service(records):
    return XmTradeEdgeProAdvancedService(_Config(), _Catalog(records))


def test_default_expiry_before_cutoff_can_use_same_day_expiry():
    service = _service({
        "NSE_FO|1": {"underlying": "NIFTY", "expiry": "2026-12-15"},
        "NSE_FO|2": {"underlying": "NIFTY", "expiry": "2026-12-22"},
        "NSE_FO|3": {"underlying": "BANKNIFTY", "expiry": "2026-12-15"},
    })
    assert service.resolve_expiry(
        "NIFTY", datetime(2026, 12, 15, 15, 59, tzinfo=IST)
    ) == "2026-12-15"


def test_default_expiry_after_cutoff_moves_to_next_catalog_expiry():
    service = _service({
        "NSE_FO|1": {"underlying": "NIFTY", "expiry": "2026-12-15"},
        "NSE_FO|2": {"underlying": "NIFTY", "expiry": "2026-12-22"},
        "NSE_FO|3": {"underlying": "BANKNIFTY", "expiry": "2026-12-18"},
    })
    assert service.resolve_expiry(
        "NIFTY", datetime(2026, 12, 15, 16, 0, tzinfo=IST)
    ) == "2026-12-22"


def test_expiry_resolution_supports_index_aliases():
    service = _service({
        "NSE_FO|1": {"underlying": "NIFTY BANK", "expiry": "2026-12-17"},
    })
    assert service.resolve_expiry(
        "BANKNIFTY", datetime(2026, 12, 15, 10, 0, tzinfo=IST)
    ) == "2026-12-17"


def test_expiry_resolution_fails_when_catalog_has_no_future_expiry():
    service = _service({
        "NSE_FO|1": {"underlying": "NIFTY", "expiry": "2026-12-15"},
    })
    with pytest.raises(OptionInstrumentRequestError):
        service.resolve_expiry(
            "NIFTY", datetime(2026, 12, 15, 16, 1, tzinfo=IST)
        )


def test_explicit_index_alias_normalizes():
    assert XmTradeEdgeProAdvancedService.normalize_index("nifty 50") == "NIFTY"


def test_unsupported_index_is_rejected():
    with pytest.raises(OptionInstrumentRequestError):
        XmTradeEdgeProAdvancedService.normalize_index("FINNIFTY")
