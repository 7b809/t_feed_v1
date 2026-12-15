"""Tests for XM-TradeEdgePro advanced option-chain request helpers."""
import asyncio
import json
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



def test_generate_runs_global_algoai_from_configured_project_directory(monkeypatch):
    service = _service({})
    captured = {}

    class _Process:
        returncode = 0

        async def communicate(self):
            return (
                json.dumps({
                    "metadata": {"index": "NIFTY", "expiry": "2026-12-22"},
                    "instruments": [{
                        "instrument_key": "NSE_FO|52819",
                        "trading_symbol": "NIFTY 26000 CE 22 DEC 26",
                    }],
                }).encode(),
                b"",
            )

    async def fake_create_subprocess_exec(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _Process()

    monkeypatch.setattr(
        "app.services.xm_tradeedgepro_advanced_service.asyncio.create_subprocess_exec",
        fake_create_subprocess_exec,
    )

    metadata, instruments, expiry = asyncio.run(
        service.generate("NIFTY", "2026-12-22")
    )

    assert captured["args"][:2] == ("bash", "-lc")
    assert captured["args"][2] == (
        "algoai run index-option-instruments --index NIFTY --expiry 2026-12-22"
    )
    assert captured["kwargs"]["cwd"] is None
    assert metadata["index"] == "NIFTY"
    assert expiry == "2026-12-22"
    assert instruments[0]["instrument_key"] == "NSE_FO|52819"


def test_generate_uses_configured_algoai_project_working_directory(monkeypatch):
    service = _service({})
    service.config.xm_tradeedgepro_option_cli_cwd = "/opt/algoai-project"
    captured = {}

    class _Process:
        returncode = 0

        async def communicate(self):
            return (
                b'{"metadata": {}, "instruments": [{"instrument_key": "NSE_FO|1", "trading_symbol": "NIFTY CE"}]}',
                b"",
            )

    async def fake_create_subprocess_exec(*args, **kwargs):
        captured["kwargs"] = kwargs
        return _Process()

    monkeypatch.setattr(
        "app.services.xm_tradeedgepro_advanced_service.asyncio.create_subprocess_exec",
        fake_create_subprocess_exec,
    )

    asyncio.run(service.generate("NIFTY", "2026-12-22"))

    assert captured["kwargs"]["cwd"] == "/opt/algoai-project"


def test_generate_converts_missing_global_command_to_actionable_error(monkeypatch):
    from app.services.xm_tradeedgepro_advanced_service import (
        OptionInstrumentCommandError,
    )

    service = _service({})

    async def missing_command(*args, **kwargs):
        raise FileNotFoundError("bash not found")

    monkeypatch.setattr(
        "app.services.xm_tradeedgepro_advanced_service.asyncio.create_subprocess_exec",
        missing_command,
    )

    with pytest.raises(OptionInstrumentCommandError, match="Unable to start"):
        asyncio.run(service.generate("NIFTY", "2026-12-22"))
