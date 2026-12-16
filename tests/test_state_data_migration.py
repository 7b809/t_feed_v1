from pathlib import Path
import json
import os
import time
from app.services.state_data_migration import migrate_legacy_state_data

def test_migrates_pivot_and_supertrend_from_legacy_tree(tmp_path):
    legacy = tmp_path / "storage"
    pivot_source = legacy / "ema" / "index" / "nifty" / "levels.json"
    supertrend_source = legacy / "mega" / "index" / "sensex" / "supertrend_5m.json"
    pivot_source.parent.mkdir(parents=True)
    supertrend_source.parent.mkdir(parents=True)
    pivot_source.write_text(json.dumps({"pivot": 100}), encoding="utf-8")
    supertrend_source.write_text(json.dumps({"trend": "up"}), encoding="utf-8")
    pivot_target, supertrend_target = tmp_path / "data" / "pivot_levels", tmp_path / "data" / "supertrend"
    result = migrate_legacy_state_data(legacy, pivot_target, supertrend_target)
    assert result["pivot_levels"] == 1 and result["supertrend"] == 1
    assert json.loads((pivot_target / "index" / "nifty" / "levels.json").read_text()) == {"pivot": 100}
    assert json.loads((supertrend_target / "index" / "sensex" / "supertrend_5m.json").read_text()) == {"trend": "up"}
    assert pivot_source.exists() and supertrend_source.exists()

def test_does_not_overwrite_newer_destination_state(tmp_path):
    legacy = tmp_path / "storage"
    source = legacy / "mega" / "index" / "nifty" / "levels.json"
    source.parent.mkdir(parents=True)
    source.write_text('{"pivot": "old"}', encoding="utf-8")
    target = tmp_path / "data" / "pivot_levels" / "index" / "nifty" / "levels.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"pivot": "new"}', encoding="utf-8")
    future = time.time() + 60
    os.utime(target, (future, future))
    result = migrate_legacy_state_data(legacy, tmp_path / "data" / "pivot_levels", tmp_path / "data" / "supertrend")
    assert result["skipped_newer"] == 1
    assert json.loads(target.read_text(encoding="utf-8")) == {"pivot": "new"}
