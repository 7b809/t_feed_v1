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
    grouped, valid, skipped = service._group_records([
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
    group_key = next(iter(grouped))
    assert group_key[:3] == ("NSE", "INDEX", "NIFTY")
    assert group_key[3] == "2026-10-29"
    assert grouped[group_key][0]["instrument_key"] == "NSE_FO|123"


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
