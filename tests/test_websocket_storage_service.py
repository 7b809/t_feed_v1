import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from services import websocket_storage_service as storage


def fixed_now():
    return datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def test_symbol_storage_persists_events_and_connection_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "WEBSOCKET_STORAGE_DIR", tmp_path)
    monkeypatch.setattr(storage, "_now", fixed_now)
    monkeypatch.setattr(storage, "_storages", {})
    item = storage.get_symbol_storage("NIFTY 25700 CE 22 DEC 26", "NSE_FO|123")
    item.increment_connection("supertrend")
    item.save("supertrend", {"event": "snapshot", "price": 100}, "snapshot")
    saved = json.loads(item.path.read_text(encoding="utf-8"))
    assert saved["connection_count"]["supertrend"] == 1
    assert saved["event_count"] == 1
    assert saved["events"][0]["data"]["price"] == 100
    assert saved["events"][0]["indicator"] == "supertrend"


def test_symbol_storage_reuses_same_day_file(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "WEBSOCKET_STORAGE_DIR", tmp_path)
    monkeypatch.setattr(storage, "_now", fixed_now)
    monkeypatch.setattr(storage, "_storages", {})
    first = storage.get_symbol_storage("NIFTY", "NSE_INDEX|Nifty 50")
    first.save("xm_tradeedgepro", {"event": "feed_ready"})
    storage._storages.clear()
    second = storage.get_symbol_storage("NIFTY", "NSE_INDEX|Nifty 50")
    assert second.data["event_count"] == 1


def test_symbol_storage_rejects_symbol_key_collision(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "WEBSOCKET_STORAGE_DIR", tmp_path)
    monkeypatch.setattr(storage, "_now", fixed_now)
    monkeypatch.setattr(storage, "_storages", {})
    storage.get_symbol_storage("NIFTY", "NSE_INDEX|Nifty 50")
    with pytest.raises(ValueError, match="different instrument key"):
        storage.get_symbol_storage("NIFTY", "NSE_FO|123")


def test_corrupt_file_is_quarantined(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "WEBSOCKET_STORAGE_DIR", tmp_path)
    monkeypatch.setattr(storage, "_now", fixed_now)
    monkeypatch.setattr(storage, "_storages", {})
    path = tmp_path / "NIFTY.json"
    path.write_text("{invalid", encoding="utf-8")
    item = storage.get_symbol_storage("NIFTY", "NSE_INDEX|Nifty 50")
    assert item.data["event_count"] == 0
    assert (tmp_path / "NIFTY.json.corrupt").exists()


def test_unsafe_empty_symbol_is_rejected():
    with pytest.raises(ValueError, match="safe filename"):
        storage._safe_filename(" !!! ")
