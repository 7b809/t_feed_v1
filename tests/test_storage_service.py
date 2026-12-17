import json

from services import storage_service


def test_save_isolated_instruments_writes_json_atomically(tmp_path, monkeypatch):
    target = tmp_path / "isolated" / "instruments_data.json"
    monkeypatch.setattr(storage_service, "ISOLATED_STORAGE_FILE", target)
    document = {"trading_date": "2026-12-17", "instruments": {"CE": {"instrument_key": "NSE_FO|1"}}}
    result = storage_service.save_isolated_instruments(document)
    assert result == str(target)
    assert json.loads(target.read_text(encoding="utf-8")) == document
    assert not target.with_suffix(".json.tmp").exists()


def test_save_isolated_instruments_serializes_datetime(tmp_path, monkeypatch):
    from datetime import datetime
    target = tmp_path / "snapshot.json"
    monkeypatch.setattr(storage_service, "ISOLATED_STORAGE_FILE", target)
    storage_service.save_isolated_instruments({"created_at": datetime(2026, 12, 17, 9, 0)})
    assert "2026-12-17T09:00:00" in target.read_text(encoding="utf-8")
