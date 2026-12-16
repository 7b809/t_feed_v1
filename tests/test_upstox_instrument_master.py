from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.instrument_store import InstrumentStore
from app.services.upstox_instrument_master_service import (
    InstrumentMasterRefreshError,
    UpstoxInstrumentMasterService,
)


def _config(root: Path):
    return SimpleNamespace(
        instrument_master_dir=root,
        _resolve=lambda path: Path(path),
        instrument_master_min_records=1,
    )


def test_group_records_uses_upstox_hierarchy_and_expiry_timestamp(tmp_path):
    store = InstrumentStore(tmp_path / "catalog")
    service = UpstoxInstrumentMasterService(_config(tmp_path / "catalog"), store)
    expiry_ms = 1793232000000
    grouped, valid, skipped, filtered = service._group_records([
        {
            "instrument_key": "NSE_FO|123",
            "exchange": "NSE",
            "underlying_type": "INDEX",
            "underlying_symbol": "NIFTY",
            "expiry": expiry_ms,
            "instrument_type": "CE",
            "trading_symbol": "NIFTY 25000 CE",
        },
        {"exchange": "NSE"},
        None,
    ])
    assert valid == 1
    assert skipped == 2
    assert filtered == 0
    group_key = next(iter(grouped))
    assert group_key[:3] == ("NSE", "INDEX", "NIFTY")
    assert group_key[3] == "2026-10-29"
    assert grouped[group_key][0]["instrument_key"] == "NSE_FO|123"



def test_group_records_keeps_only_bse_nse_index_and_all_global_records(tmp_path):
    store = InstrumentStore(tmp_path / "catalog")
    service = UpstoxInstrumentMasterService(_config(tmp_path / "catalog"), store)
    grouped, valid, skipped, filtered = service._group_records([
        {
            "instrument_key": "NSE_INDEX|Nifty 50",
            "exchange": "NSE",
            "underlying_type": "INDEX",
            "underlying_symbol": "NIFTY",
            "instrument_type": "INDEX",
        },
        {
            "instrument_key": "BSE_INDEX|SENSEX",
            "exchange": "BSE",
            "underlying_type": "INDEX",
            "underlying_symbol": "SENSEX",
            "instrument_type": "INDEX",
        },
        {
            "instrument_key": "NSE_EQ|RELIANCE",
            "exchange": "NSE",
            "underlying_type": "EQUITY",
            "underlying_symbol": "RELIANCE",
            "instrument_type": "EQ",
        },
        {
            "instrument_key": "BSE_FO|123",
            "exchange": "BSE",
            "underlying_type": "DERIVATIVES",
            "underlying_symbol": "SENSEX",
            "instrument_type": "CE",
        },
        {
            "instrument_key": "MCX_FO|456",
            "exchange": "MCX",
            "underlying_type": "COM",
            "underlying_symbol": "CRUDEOIL",
            "instrument_type": "FUT",
        },
        {
            "instrument_key": "GLOBAL_INDEX|GIFT NIFTY",
            "exchange": "GLOBAL",
            "underlying_type": "UNKNOWN",
            "underlying_symbol": "GIFT_NIFTY",
            "instrument_type": "INDEX",
        },
        {
            "instrument_key": "GLOBAL_MISC|WTI",
            "exchange": "GLOBAL",
            "underlying_type": "COMMODITY",
            "underlying_symbol": "OIL_WTI",
            "instrument_type": "INDEX",
        },
    ])

    assert valid == 4
    assert skipped == 0
    assert filtered == 3
    exchanges = {key[0] for key in grouped}
    assert exchanges == {"BSE", "NSE", "GLOBAL"}
    assert all(key[1] == "INDEX" for key in grouped if key[0] in {"BSE", "NSE"})
    assert sum(len(records) for records in grouped.values()) == 4
    global_records = [
        row for key, records in grouped.items() if key[0] == "GLOBAL" for row in records
    ]
    assert {row["instrument_key"] for row in global_records} == {
        "GLOBAL_INDEX|GIFT NIFTY", "GLOBAL_MISC|WTI"
    }


def test_staging_validation_rejects_mcx_and_non_index_exchange_paths(tmp_path):
    store = InstrumentStore(tmp_path / "catalog")
    service = UpstoxInstrumentMasterService(_config(tmp_path / "catalog"), store)
    stage = tmp_path / "staging"
    bad_file = stage / "MCX" / "COM" / "CRUDEOIL" / "NO_EXPIRY" / "FUT.json"
    bad_file.parent.mkdir(parents=True)
    bad_file.write_text(json.dumps([{"instrument_key": "MCX_FO|1"}]), encoding="utf-8")

    with pytest.raises(InstrumentMasterRefreshError, match="disallowed exchange"):
        service._validate_staging(stage, expected=1, expected_files=1)


def test_instrument_store_reads_grouped_json_recursively(tmp_path):
    root = tmp_path / "instrument_keys"
    target = root / "NSE" / "INDEX" / "NIFTY" / "NO_EXPIRY" / "INDEX.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps([
        {"instrument_key": "NSE_INDEX|Nifty 50", "name": "Nifty 50"},
        {"instrument_key": "NSE_INDEX|Nifty Bank", "name": "Nifty Bank"},
    ]), encoding="utf-8")

    store = InstrumentStore(root)
    assert store.count() == 2
    assert store.require("NSE_INDEX|Nifty 50")["trading_symbol"] == "Nifty 50"


def test_failed_publish_restores_previous_catalog(tmp_path):
    root = tmp_path / "instrument_keys"
    old_file = root / "NSE" / "INDEX" / "NIFTY" / "NO_EXPIRY" / "INDEX.json"
    old_file.parent.mkdir(parents=True)
    old_file.write_text(json.dumps([
        {"instrument_key": "OLD|1", "name": "old"}
    ]), encoding="utf-8")
    store = InstrumentStore(root)
    service = UpstoxInstrumentMasterService(_config(root), store)

    stage = tmp_path / "staging"
    new_file = stage / "NSE" / "INDEX" / "NIFTY" / "NO_EXPIRY" / "INDEX.json"
    new_file.parent.mkdir(parents=True)
    new_file.write_text(json.dumps([
        {"instrument_key": "NEW|1", "name": "new"}
    ]), encoding="utf-8")

    with pytest.raises(InstrumentMasterRefreshError):
        service._publish_and_reload(stage, minimum_count=2)

    assert store.count() == 1
    assert store.has("OLD|1")
    assert not store.has("NEW|1")
    assert old_file.exists()
