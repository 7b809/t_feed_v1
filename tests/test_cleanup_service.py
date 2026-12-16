from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import cleanup_service


def _config(root: Path, cleanup_dirs: list[Path]):
    persistent = root / "data"
    return SimpleNamespace(
        cleanup_dirs_list=cleanup_dirs,
        instruments_file=persistent / "instrument_keys",
        pivot_levels_path=persistent / "pivot_levels",
        supertrend_state_path=persistent / "supertrend",
        xm_tradeedgepro_state_path=persistent / "xm_tradeedgepro",
        logs_path=root / "logs",
    )


def test_cleanup_removes_configured_temporary_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    target = tmp_path / "tmp" / "download"
    target.mkdir(parents=True)
    (target / "partial.zip").write_text("temporary", encoding="utf-8")

    cleanup_service.cleanup_configured_dirs(_config(tmp_path, [target]), phase="startup")

    assert not target.exists()


def test_cleanup_preserves_persistent_instrument_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    target = tmp_path / "data" / "instrument_keys"
    target.mkdir(parents=True)
    (target / "catalog.json").write_text("{}", encoding="utf-8")

    cleanup_service.cleanup_configured_dirs(_config(tmp_path, [target]), phase="shutdown")

    assert (target / "catalog.json").exists()


def test_cleanup_refuses_project_root_and_parent_of_persistent_data(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    cleanup_service.cleanup_configured_dirs(
        _config(tmp_path, [tmp_path, tmp_path / "data"]), phase="startup"
    )

    assert tmp_path.exists()
    assert not (tmp_path / "data").exists()


def test_cleanup_refuses_path_outside_project_root(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")

    cleanup_service.cleanup_configured_dirs(_config(root, [outside]), phase="startup")

    assert (outside / "keep.txt").exists()


def test_cleanup_continues_after_one_target_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    protected = tmp_path / "data" / "pivot_levels"
    good = tmp_path / "tmp" / "work"
    protected.mkdir(parents=True)
    good.mkdir(parents=True)
    (good / "temp.txt").write_text("remove", encoding="utf-8")

    cleanup_service.cleanup_configured_dirs(
        _config(tmp_path, [protected, good]), phase="shutdown"
    )

    assert protected.exists()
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

    cleanup_service.cleanup_configured_dirs(_config(tmp_path, [link]), phase="startup")

    assert (outside / "keep.txt").exists()


def test_clear_data_directory_removes_all_children_but_keeps_data_root(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    data = tmp_path / "data"
    nested = data / "instrument_keys" / "nested"
    nested.mkdir(parents=True)
    (nested / "catalog.json").write_text("{}", encoding="utf-8")
    (data / "runtime.tmp").write_text("temporary", encoding="utf-8")

    cleanup_service.clear_data_directory(phase="startup")

    assert data.is_dir()
    assert list(data.iterdir()) == []


def test_clear_data_directory_unlinks_symlink_without_touching_target(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup_service, "PROJECT_ROOT", tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    link = data / "external"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")

    cleanup_service.clear_data_directory(phase="shutdown")

    assert not link.exists()
    assert keep.read_text(encoding="utf-8") == "keep"
    assert list(data.iterdir()) == []
