from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import cleanup_service


def _config(root: Path, cleanup_dirs: list[Path]):
    persistent = root / "data"
    instruments = persistent / "instrument_keys"
    pivots = persistent / "pivot_levels"
    supertrend = persistent / "supertrend"
    xm = persistent / "xm_tradeedgepro"
    return SimpleNamespace(
        cleanup_dirs_list=cleanup_dirs,
        instruments_file=instruments,
        pivot_levels_path=pivots,
        supertrend_state_path=supertrend,
        xm_tradeedgepro_state_path=xm,
    )


def test_cleanup_removes_configured_temporary_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    target = tmp_path / "tmp" / "download"
    target.mkdir(parents=True)
    (target / "partial.zip").write_text("temporary", encoding="utf-8")
    config = _config(tmp_path, [target])

    cleanup_service.cleanup_configured_dirs(config, phase="startup")

    assert not target.exists()


def test_cleanup_preserves_persistent_instrument_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    target = tmp_path / "data" / "instrument_keys"
    target.mkdir(parents=True)
    (target / "catalog.json").write_text("{}", encoding="utf-8")
    config = _config(tmp_path, [target])

    cleanup_service.cleanup_configured_dirs(config, phase="shutdown")

    assert (target / "catalog.json").exists()


def test_cleanup_refuses_project_root_and_parent_of_persistent_data(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    config = _config(tmp_path, [tmp_path, tmp_path / "data"])
    cleanup_service.cleanup_configured_dirs(config, phase="startup")

    assert tmp_path.exists()
    assert (tmp_path / "data").exists()


def test_cleanup_refuses_path_outside_project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path / "project")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    config = _config(tmp_path / "project", [outside])

    cleanup_service.cleanup_configured_dirs(config, phase="startup")

    assert (outside / "keep.txt").exists()


def test_cleanup_continues_after_one_target_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    bad = tmp_path / "data" / "pivot_levels"
    good = tmp_path / "tmp" / "work"
    bad.mkdir(parents=True)
    good.mkdir(parents=True)
    (good / "temp.txt").write_text("remove", encoding="utf-8")
    config = _config(tmp_path, [bad, good])

    cleanup_service.cleanup_configured_dirs(config, phase="shutdown")

    assert bad.exists()
    assert not good.exists()


def test_cleanup_refuses_symlink_target(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    link = tmp_path / "tmp_link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")
    config = _config(tmp_path, [link])

    cleanup_service.cleanup_configured_dirs(config, phase="startup")

    assert (outside / "keep.txt").exists()
