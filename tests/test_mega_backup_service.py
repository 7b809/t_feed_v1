from __future__ import annotations
import json, zipfile
from datetime import datetime, timedelta
from pathlib import Path
from services.mega_backup_service import DailyMegaBackupService

class FakeMega:
    def __init__(self, fail_upload=False):
        self.root_id="root"; self.fail_upload=fail_upload; self.destroyed=[]; self.counter=0
        self.files={"folder":{"p":"root","t":1,"a":{"n":"consumer_agent_app"}}}
    def get_files(self): return dict(self.files)
    def create_folder_at(self,name,parent):
        self.counter+=1; key=f"folder-{self.counter}"
        self.files[key]={"p":parent,"t":1,"a":{"n":name}}; return key
    def upload(self,local_path,dest,dest_filename):
        if self.fail_upload: raise RuntimeError("upload failed")
        self.counter+=1; self.files[f"upload-{self.counter}"]={"p":dest,"t":0,
            "a":{"n":dest_filename},"s":Path(local_path).stat().st_size}
    def destroy(self,key): self.destroyed.append(key); self.files.pop(key,None)
    def get_link(self,node): return "https://mega.test/backup"

def make_service(tmp_path,fake):
    storage=tmp_path/"storage"
    (storage/"isolated"/"candles_data").mkdir(parents=True)
    (storage/"websockets_feed").mkdir()
    (storage/"isolated"/"candles_data"/"NIFTY.json").write_text(json.dumps({"candles":[1,2]}))
    (storage/"websockets_feed"/"NIFTY.json").write_text("{}")
    (storage/"partial.tmp").write_text("partial")
    svc=DailyMegaBackupService(storage_dir=storage,staging_dir=tmp_path/"backups"/"mega",
        app_name="consumer-agent",mega_email="test@example.com",mega_password="secret",
        mega_backup_root="consumer_agent_app",retention=10)
    svc._mega_client=lambda:fake
    return svc,storage

def test_archive_contains_storage_tree_skips_tmp_and_preserves_source(tmp_path):
    service,storage=make_service(tmp_path,FakeMega())
    archive,stats=service._create_archive("20261217")
    try:
        with zipfile.ZipFile(archive) as z:
            names=z.namelist()
            assert "storage/isolated/candles_data/NIFTY.json" in names
            assert "storage/websockets_feed/NIFTY.json" in names
            assert "storage/partial.tmp" not in names
            assert "storage/BACKUP_MANIFEST.txt" in names
            assert z.testzip() is None
        assert stats=={"files_added":2,"files_skipped":1}
        assert (storage/"isolated"/"candles_data"/"NIFTY.json").exists()
    finally: archive.unlink(missing_ok=True)

def test_successful_upload_verifies_and_retains_latest_ten(tmp_path):
    fake=FakeMega(); service,_=make_service(tmp_path,fake)
    today=datetime.now(service.timezone).date()
    for age in range(1,13):
        date=(today-timedelta(days=age)).strftime("%Y%m%d")
        fake.files[f"old-{age}"]={"p":"folder","t":0,"a":{"n":f"{date}_storage.zip"},"s":50}
    result=service.run_backup("test")
    assert result["status"]=="uploaded" and result["sha256"]
    assert result["retention_deleted"]==3
    assert not list((tmp_path/"backups"/"mega").glob("*.zip"))

def test_failed_upload_does_not_delete_remote_archives(tmp_path):
    fake=FakeMega(fail_upload=True); service,_=make_service(tmp_path,fake)
    fake.files["old"]={"p":"folder","t":0,"a":{"n":"20261201_storage.zip"},"s":50}
    result=service.run_backup("test")
    assert result["status"]=="failed" and fake.destroyed==[]
    assert "old" in fake.files
    assert not list((tmp_path/"backups"/"mega").glob("*.zip"))

def test_empty_storage_refuses_empty_archive(tmp_path):
    storage=tmp_path/"storage"; storage.mkdir()
    service=DailyMegaBackupService(storage_dir=storage,staging_dir=tmp_path/"backup",
        app_name="consumer-agent",mega_email="a@b.test",mega_password="x",mega_backup_root="consumer_agent_app")
    assert service.run_backup("test")["status"]=="failed"
