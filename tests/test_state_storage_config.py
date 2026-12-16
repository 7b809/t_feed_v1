from pathlib import Path
from app.config import settings

def test_runtime_state_directories_are_separate_under_data():
    assert settings.instruments_file == settings._resolve(Path("./data/instrument_keys"))
    assert settings.pivot_levels_path == settings._resolve(Path("./data/pivot_levels"))
    assert settings.supertrend_state_path == settings._resolve(Path("./data/supertrend"))
    assert settings.xm_tradeedgepro_state_path == settings._resolve(Path("./data/xm_tradeedgepro"))
    assert len({settings.instruments_file, settings.pivot_levels_path, settings.supertrend_state_path, settings.xm_tradeedgepro_state_path}) == 4

def test_legacy_shared_state_root_is_not_a_runtime_setting():
    assert not hasattr(settings, "state_storage_dir")
    assert not hasattr(settings, "destination_dir")
