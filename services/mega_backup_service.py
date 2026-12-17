"""Daily ZIP backup of storage/ to MEGA with verification and retention."""
from __future__ import annotations
import hashlib, html, logging, os, re, threading, zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
_ARCHIVE_RE = re.compile(r"^(\d{8})_storage\.zip$")

class DailyMegaBackupService:
    def __init__(self, *, storage_dir: Path, staging_dir: Path, app_name: str,
                 mega_email: str, mega_password: str, mega_backup_root: str,
                 retention: int = 10, timezone_name: str = "Asia/Kolkata",
                 telegram_sender=None, state_collection: Any = None):
        self.storage_dir = Path(storage_dir).expanduser().resolve()
        self.staging_dir = Path(staging_dir).expanduser().resolve()
        self.app_name, self.mega_email = app_name, mega_email.strip()
        self.mega_password = mega_password
        self.mega_backup_root = mega_backup_root.strip().strip("/")
        self.retention, self.timezone = int(retention), ZoneInfo(timezone_name)
        self.telegram_sender, self.state_collection = telegram_sender, state_collection
        self._lock = threading.Lock()
        if not self.mega_backup_root or not self.mega_email or not self.mega_password:
            raise ValueError("MEGA_BACKUP_ROOT, MEGA_EMAIL and MEGA_PASSWORD are required")
        if self.retention < 1:
            raise ValueError("MEGA_BACKUP_RETENTION must be >= 1")

    def run_backup(self, reason="scheduled"):
        if not self._lock.acquire(blocking=False):
            return {"status": "skipped", "reason": "backup_already_running"}
        started = datetime.now(self.timezone)
        try:
            self._notify(f"📦 <b>{html.escape(self.app_name)} MEGA backup started</b>",
                         f"Trigger: <code>{html.escape(reason)}</code>\nDestination: <code>{html.escape(self.mega_backup_root)}/</code>")
            try:
                result = self._run_locked(reason)
            except Exception as exc:
                logger.exception("MEGA storage backup failed")
                result = {"status": "failed", "reason": reason,
                          "date": datetime.now(self.timezone).strftime("%Y%m%d"),
                          "error": f"{type(exc).__name__}: {exc}",
                          "updated_at": datetime.now(timezone.utc)}
                self._write_state(result)
            self._notify_result(result)
            logger.info("MEGA backup finished status=%s duration=%.2fs",
                        result.get("status"), (datetime.now(self.timezone)-started).total_seconds())
            return result
        finally:
            self._lock.release()

    def wait_for_idle(self):
        self._lock.acquire()
        self._lock.release()

    def _run_locked(self, reason):
        date_key = datetime.now(self.timezone).strftime("%Y%m%d")
        filename, archive_path = f"{date_key}_storage.zip", None
        try:
            archive_path, stats = self._create_archive(date_key)
            size, checksum = archive_path.stat().st_size, self._sha256(archive_path)
            mega, folder_id, link = self._upload_and_verify(archive_path, filename)
            deleted, retention_error = self._apply_retention(mega, folder_id, filename)
            result = {"status":"uploaded","reason":reason,"date":date_key,"filename":filename,
                "remote_path":f"{self.mega_backup_root}/{filename}","mega_link":link,
                "size_bytes":size,"sha256":checksum,"files_added":stats["files_added"],
                "files_skipped":stats["files_skipped"],"retention":self.retention,
                "retention_deleted":deleted,"retention_error":retention_error,
                "updated_at":datetime.now(timezone.utc)}
            self._write_state(result)
            return result
        except Exception as exc:
            self._write_state({"status":"failed","reason":reason,"date":date_key,
                "filename":filename,"error":f"{type(exc).__name__}: {exc}",
                "updated_at":datetime.now(timezone.utc)})
            raise
        finally:
            if archive_path is not None:
                try: archive_path.unlink(missing_ok=True)
                except OSError: logger.exception("Could not remove temporary ZIP %s", archive_path)

    def _create_archive(self, date_key):
        source, staging = self.storage_dir, self.staging_dir
        if not source.is_dir(): raise FileNotFoundError(f"Storage directory missing: {source}")
        if staging == source or source in staging.parents:
            raise ValueError("MEGA backup staging directory must be outside storage/")
        staging.mkdir(parents=True, exist_ok=True)
        target = staging / f"{date_key}_{uuid4().hex}_storage.zip"
        added = skipped = 0
        try:
            with zipfile.ZipFile(target,"w",zipfile.ZIP_DEFLATED,compresslevel=6,allowZip64=True) as archive:
                for root, dirs, names in os.walk(source,topdown=True,followlinks=False):
                    current=Path(root)
                    dirs[:] = [d for d in dirs if not (current/d).is_symlink()]
                    for name in names:
                        path=current/name
                        if path.is_symlink() or not path.is_file() or name.endswith(".tmp"):
                            skipped += 1
                            continue
                        try:
                            archive.write(path,arcname=(Path("storage")/path.relative_to(source)).as_posix())
                            added += 1
                        except (OSError,PermissionError,zipfile.BadZipFile):
                            skipped += 1
                            logger.exception("Skipping unreadable storage file %s",path)
                if added == 0: raise ValueError("storage/ has no readable files; refusing empty backup")
                archive.writestr("storage/BACKUP_MANIFEST.txt",
                    f"Project: {self.app_name}\nDate: {date_key}\nCreated: {datetime.now(self.timezone).isoformat()}\nFiles included: {added}\nFiles skipped: {skipped}\n")
            with zipfile.ZipFile(target,"r") as check:
                bad=check.testzip()
                if bad: raise zipfile.BadZipFile(f"ZIP integrity failed at {bad}")
            return target,{"files_added":added,"files_skipped":skipped}
        except Exception:
            target.unlink(missing_ok=True)
            raise

    def _mega_client(self):
        try: from mega_sdk import Mega
        except ImportError as exc: raise RuntimeError("Install mega-sdk to enable MEGA backups") from exc
        client=Mega()
        client.login(self.mega_email,self.mega_password)
        return client

    @staticmethod
    def _find_folder(files,parent,name):
        for handle,node in files.items():
            if node.get("p")==parent and node.get("t")==1 and (node.get("a") or {}).get("n")==name:
                return handle
        return None

    def _get_folder(self,mega):
        parent=mega.root_id
        for segment in self.mega_backup_root.split("/"):
            folder=self._find_folder(mega.get_files(),parent,segment)
            if folder is None: folder=mega.create_folder_at(segment,parent)
            parent=folder
        return parent

    def _upload_and_verify(self,path,filename):
        mega=self._mega_client()
        folder=self._get_folder(mega)
        before=set(mega.get_files())
        mega.upload(str(path),dest=folder,dest_filename=filename)
        files=mega.get_files()
        size=path.stat().st_size
        matches=[(h,n) for h,n in files.items() if h not in before and n.get("p")==folder
                 and (n.get("a") or {}).get("n")==filename and int(n.get("s",-1))==size]
        if not matches: raise RuntimeError("MEGA upload verification failed (filename/size mismatch)")
        handle,node=matches[-1]
        for old,entry in files.items():
            if old!=handle and entry.get("p")==folder and (entry.get("a") or {}).get("n")==filename:
                try: mega.destroy(old)
                except Exception: logger.exception("Could not remove duplicate daily MEGA archive %s",old)
        try: link=mega.get_link((handle,node))
        except Exception: logger.exception("Could not create MEGA share link"); link=None
        return mega,folder,link

    def _apply_retention(self,mega,folder,keep_filename):
        archives=[]
        for handle,node in mega.get_files().items():
            if node.get("p")!=folder or node.get("t")==1: continue
            name=(node.get("a") or {}).get("n","")
            match=_ARCHIVE_RE.fullmatch(name)
            if match: archives.append((match.group(1),name,handle))
        archives.sort(key=lambda item:item[0],reverse=True)
        keep={name for _,name,_ in archives[:self.retention]}
        keep.add(keep_filename)
        deleted,errors=0,[]
        for _,name,handle in archives:
            if name in keep: continue
            try: mega.destroy(handle); deleted+=1
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
                logger.exception("MEGA retention failed for %s",name)
        return deleted,"; ".join(errors) if errors else None

    def _write_state(self,result):
        if self.state_collection is None: return
        key=str(result.get("date") or datetime.now(self.timezone).strftime("%Y%m%d"))
        doc=dict(result); doc["_id"]=key
        try: self.state_collection.replace_one({"_id":key},doc,upsert=True)
        except Exception: logger.exception("Could not persist MEGA backup status")

    def _notify(self,title,message):
        if self.telegram_sender:
            try: self.telegram_sender(f"{title}\n{message}")
            except Exception: logger.exception("MEGA Telegram notification failed")

    def _notify_result(self,result):
        status=result.get("status","unknown")
        title=f"📦 <b>{html.escape(self.app_name)} MEGA backup {html.escape(str(status).upper())}</b>"
        lines=[f"Date: <code>{html.escape(str(result.get('date','—')))}</code>",
               f"Status: <code>{html.escape(str(status))}</code>"]
        for key,label in (("remote_path","MEGA path"),("size_bytes","Size bytes"),("sha256","SHA-256"),
                          ("retention_deleted","Old archives deleted"),("retention_error","Retention warning"),("error","Error")):
            if result.get(key) is not None: lines.append(f"{label}: <code>{html.escape(str(result[key]))}</code>")
        self._notify(title,"\n".join(lines))

    @staticmethod
    def _sha256(path):
        digest=hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b""): digest.update(chunk)
        return digest.hexdigest()
