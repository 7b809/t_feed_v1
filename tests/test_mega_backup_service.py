from __future__ import annotations

import sys
import types
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from app.services.mega_backup_service import DailyMegaBackupService, IST


class FakeMega:
    def __init__(self, *, fail_upload: bool = False):
        self.root_id = "root"
        self.fail_upload = fail_upload
        self.destroyed = []
        self.files = {
            "folder": {"p": "root", "t": 1, "a": {"n": "ema_project"}},
        }
        self.next_id = 0

    def login(self, email, password):
        assert email == "test@example.com"
        assert password == "test-password"

    def get_files(self):
        return dict(self.files)

    def create_folder_at(self, name, parent):
        self.files["folder"] = {"p": parent, "t": 1, "a": {"n": name}}
        return "folder"

    def upload(self, local_path, dest, dest_filename):
        if self.fail_upload:
            raise RuntimeError("simulated MEGA upload failure")
        self.next_id += 1
        self.files[f"new-{self.next_id}"] = {
            "p": dest, "t": 0,
            "a": {"n": dest_filename},
            "s": Path(local_path).stat().st_size,
        }

    def destroy(self, handle):
        self.destroyed.append(handle)
        self.files.pop(handle, None)

    def get_link(self, node):
        return "https://mega.example.test/backup"


def _service(tmp_path: Path, mega: FakeMega) -> DailyMegaBackupService:
    data = tmp_path / "data"
    (data / "instrument_keys" / "nested").mkdir(parents=True)
    (data / "pivot_levels").mkdir()
    (data / "instrument_keys" / "nested" / "catalog.json").write_text(
        "instrument catalog", encoding="utf-8"
    )
    (data / "pivot_levels" / "levels.json").write_text("{}", encoding="utf-8")
    (data / "ticks.json").write_text('{"ticks": []}', encoding="utf-8")
    (data / "partial.tmp").write_text("skip", encoding="utf-8")
    return DailyMegaBackupService(
        data_dir=data,
        staging_dir=tmp_path / "backups" / "mega",
        app_name="ema_v1",
        mega_email="test@example.com",
        mega_password="test-password",
        mega_folder="ema_project",
        retention=10,
    )


def _install_fake_mega(monkeypatch, fake: FakeMega):
    monkeypatch.setitem(
        sys.modules,
        "mega_sdk",
        types.SimpleNamespace(Mega=lambda: fake),
    )


def test_archive_excludes_instrument_keys_without_deleting_source(tmp_path, monkeypatch):
    fake = FakeMega()
    _install_fake_mega(monkeypatch, fake)
    service = _service(tmp_path, fake)

    archive_path, stats = service._create_archive("20261217")
    try:
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            assert "data/pivot_levels/levels.json" in names
            assert "data/ticks.json" in names
            assert not any("instrument_keys" in name for name in names)
            assert not any(name.endswith("partial.tmp") for name in names)
            assert archive.testzip() is None
        assert stats["files_added"] == 2
        assert (tmp_path / "data" / "instrument_keys" / "nested" / "catalog.json").exists()
    finally:
        archive_path.unlink(missing_ok=True)


def test_successful_upload_verifies_then_keeps_latest_ten_archives(tmp_path, monkeypatch):
    fake = FakeMega()
    _install_fake_mega(monkeypatch, fake)
    service = _service(tmp_path, fake)
    today = datetime.now(IST).date()
    for days_ago in range(1, 13):
        date_key = (today - timedelta(days=days_ago)).strftime("%Y%m%d")
        handle = f"old-{days_ago}"
        fake.files[handle] = {
            "p": "folder", "t": 0,
            "a": {"n": f"{date_key}_data.zip"}, "s": 100,
        }

    result = service.run_backup(reason="test")

    assert result["status"] == "uploaded"
    assert result["sha256"]
    assert result["retention_deleted"] == 3
    remaining = [
        node["a"]["n"] for node in fake.files.values()
        if node.get("p") == "folder" and node.get("t") == 0
        and node.get("a", {}).get("n", "").endswith("_data.zip")
    ]
    assert len(remaining) == 10
    assert f"{today.strftime('%Y%m%d')}_data.zip" in remaining
    assert list((tmp_path / "backups" / "mega").glob("*.zip")) == []


def test_failed_upload_does_not_delete_existing_remote_backups(tmp_path, monkeypatch):
    fake = FakeMega(fail_upload=True)
    _install_fake_mega(monkeypatch, fake)
    service = _service(tmp_path, fake)
    fake.files["old-backup"] = {
        "p": "folder", "t": 0,
        "a": {"n": "20261201_data.zip"}, "s": 100,
    }

    result = service.run_backup(reason="test")

    assert result["status"] == "failed"
    assert fake.destroyed == []
    assert "old-backup" in fake.files
    assert list((tmp_path / "backups" / "mega").glob("*.zip")) == []
