from pathlib import Path

from app.config import settings


def test_indicator_state_directory_is_separate_from_instrument_catalog():
    assert settings.destination_dir == settings._resolve(Path("./storage/mega"))
    assert settings.instruments_file == settings._resolve(Path("./data/instrument_keys"))
    assert settings.destination_dir != settings.instruments_file
