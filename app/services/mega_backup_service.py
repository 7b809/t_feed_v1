"""Create, verify, upload and retain daily EMA project data backups on MEGA."""
from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
_ARCHIVE_RE = re.compile(r"^(\d{8})_data\.zip$")


class DailyMegaBackupService:
    """Serialised daily ZIP backup service. Source data is never modified."""

    def __init__(
        self, *, data_dir: Path, staging_dir: Path, app_name: str,
        mega_email: str, mega_password: str, mega_folder: str,
        retention: int = 10, state_collection: Any = None,
        telegram_sender=None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.staging_dir = Path(staging_dir).expanduser().resolve()
        self.app_name = app_name
        self.mega_email = mega_email
        self.mega_password = mega_password
        self.mega_folder = mega_folder.strip().strip("/")
        self.retention = int(retention)
        self.state_collection = state_collection
        self.telegram_sender = telegram_sender
        self._lock = threading.Lock()

    def run_backup(self, reason: str = "scheduled") -> dict[str, Any]:
        """Run one backup; overlapping manual/scheduled calls are rejected."""
        if not self._lock.acquire(blocking=False):
            return {"status": "skipped", "reason": "backup_already_running"}
        try:
            started = datetime.now(IST)
            self._notify(
                f"📦 <b>{html.escape(self.app_name)} MEGA backup started</b>",
                f"Trigger: <code>{html.escape(reason)}</code>\n"
                f"Destination: <code>{html.escape(self.mega_folder)}/</code>",
            )
            try:
                result = self._run_locked(reason)
            except Exception as exc:
                logger.exception("MEGA data backup failed")
                result = {
                    "status": "failed",
                    "reason": reason,
                    "date": datetime.now(IST).strftime("%Y%m%d"),
                    "error": f"{type(exc).__name__}: {exc}",
                    "updated_at": datetime.now(timezone.utc),
                }
                self._write_state(result)
            self._notify_result(result)
            logger.info(
                "MEGA backup finished status=%s duration=%.2fs",
                result.get("status"), (datetime.now(IST) - started).total_seconds(),
            )
            return result
        finally:
            self._lock.release()

    def wait_for_idle(self) -> None:
        """Block until an active scheduled or manual backup has finished."""
        self._lock.acquire()
        self._lock.release()

    def _run_locked(self, reason: str) -> dict[str, Any]:
        date_key = datetime.now(IST).strftime("%Y%m%d")
        filename = f"{date_key}_data.zip"
        archive_path: Path | None = None
        try:
            archive_path, stats = self._create_archive(date_key)
            archive_size = archive_path.stat().st_size
            checksum = self._sha256(archive_path)
            mega, folder_id, uploaded_handle, link = self._upload_and_verify(
                archive_path, filename
            )
            # Retention is deliberately after upload verification. A failed
            # upload can never cause an existing remote backup to be pruned.
            deleted, retention_error = self._apply_retention(
                mega, folder_id, keep_filename=filename
            )
            result = {
                "status": "uploaded",
                "reason": reason,
                "date": date_key,
                "filename": filename,
                "remote_path": f"{self.mega_folder}/{filename}",
                "mega_link": link,
                "size_bytes": archive_size,
                "sha256": checksum,
                "files_added": stats["files_added"],
                "files_skipped": stats["files_skipped"],
                "retention": self.retention,
                "retention_deleted": deleted,
                "retention_error": retention_error,
                "updated_at": datetime.now(timezone.utc),
                "updated_at_ist": datetime.now(IST).isoformat(),
            }
            self._write_state(result)
            logger.info(
                "MEGA archive verified filename=%s bytes=%d sha256=%s retained=%d deleted=%d",
                filename, archive_size, checksum, self.retention, deleted,
            )
            return result
        except Exception as exc:
            result = {
                "status": "failed",
                "reason": reason,
                "date": date_key,
                "filename": filename,
                "remote_path": f"{self.mega_folder}/{filename}",
                "error": f"{type(exc).__name__}: {exc}",
                "updated_at": datetime.now(timezone.utc),
                "updated_at_ist": datetime.now(IST).isoformat(),
            }
            self._write_state(result)
            raise
        finally:
            if archive_path is not None:
                try:
                    archive_path.unlink(missing_ok=True)
                except OSError:
                    logger.exception("Could not remove temporary MEGA ZIP %s", archive_path)

    def _create_archive(self, date_key: str) -> tuple[Path, dict[str, int]]:
        source = self.data_dir
        staging = self.staging_dir
        if not source.is_dir():
            raise FileNotFoundError(f"DATA_DIR does not exist: {source}")
        if staging == source or source in staging.parents:
            raise ValueError("MEGA_BACKUP_STAGING_DIR must be outside DATA_DIR")
        staging.mkdir(parents=True, exist_ok=True)
        final_path = staging / f"{date_key}_{uuid4().hex}_data.zip"
        added = skipped = 0
        try:
            with zipfile.ZipFile(
                final_path, "w", compression=zipfile.ZIP_DEFLATED,
                compresslevel=6, allowZip64=True,
            ) as archive:
                for root, dirs, files in os.walk(source, topdown=True, followlinks=False):
                    current = Path(root)
                    # Exclude only the top-level data/instrument_keys tree.
                    dirs[:] = [
                        name for name in dirs
                        if not (current == source and name == "instrument_keys")
                        and not (current / name).is_symlink()
                    ]
                    for name in files:
                        path = current / name
                        if path.is_symlink() or not path.is_file() or name.endswith(".tmp"):
                            skipped += 1
                            continue
                        try:
                            archive.write(
                                path,
                                arcname=(Path(source.name) / path.relative_to(source)).as_posix(),
                            )
                            added += 1
                        except (OSError, PermissionError, zipfile.BadZipFile):
                            skipped += 1
                            logger.exception("Skipping unreadable backup file %s", path)
                if added == 0:
                    raise ValueError("DATA_DIR contains no readable files; refusing empty backup")
                archive.writestr(
                    f"{source.name}/BACKUP_MANIFEST.txt",
                    f"Project: {self.app_name}\nDate (IST): {date_key}\n"
                    f"Created (IST): {datetime.now(IST).isoformat()}\n"
                    f"Files included: {added}\nFiles skipped: {skipped}\n"
                    "Excluded: data/instrument_keys/\n",
                )
            with zipfile.ZipFile(final_path, "r") as check:
                bad_member = check.testzip()
                if bad_member:
                    raise zipfile.BadZipFile(f"ZIP integrity check failed at {bad_member}")
            return final_path, {"files_added": added, "files_skipped": skipped}
        except Exception:
            final_path.unlink(missing_ok=True)
            raise

    def _mega_client(self):
        try:
            from mega_sdk import Mega
        except ImportError as exc:
            raise RuntimeError("Install mega-sdk>=0.1.1 to enable MEGA backups") from exc
        if not self.mega_email or not self.mega_password:
            raise RuntimeError("MEGA_EMAIL and MEGA_PASSWORD must be configured in the server .env")
        mega = Mega()
        mega.login(self.mega_email, self.mega_password)
        return mega

    @staticmethod
    def _find_folder(files: dict, parent_id: str, folder_name: str):
        for handle, node in files.items():
            if node.get("p") == parent_id and node.get("t") == 1:
                if (node.get("a") or {}).get("n") == folder_name:
                    return handle
        return None

    def _upload_and_verify(self, archive_path: Path, filename: str):
        mega = self._mega_client()
        files = mega.get_files()
        folder_id = self._find_folder(files, mega.root_id, self.mega_folder)
        if not folder_id:
            folder_id = mega.create_folder_at(self.mega_folder, mega.root_id)
        # Only accept a newly-created remote node as proof of this upload;
        # an older same-name/same-size archive must not mask an upload failure.
        previous_handles = set(files)
        mega.upload(str(archive_path), dest=folder_id, dest_filename=filename)
        files = mega.get_files()
        expected_size = archive_path.stat().st_size
        matches = [
            (handle, node) for handle, node in files.items()
            if handle not in previous_handles
            and node.get("p") == folder_id
            and (node.get("a") or {}).get("n") == filename
            and int(node.get("s", -1)) == expected_size
        ]
        if not matches:
            raise RuntimeError("MEGA upload verification failed: filename/size did not match")
        uploaded_handle, uploaded_node = matches[-1]
        # Remove same-date duplicate nodes only after the new upload is verified.
        for handle, node in files.items():
            if handle != uploaded_handle and node.get("p") == folder_id:
                if (node.get("a") or {}).get("n") == filename:
                    try:
                        mega.destroy(handle)
                    except Exception:
                        logger.exception("Could not remove duplicate same-date MEGA node %s", handle)
        link = None
        try:
            link = mega.get_link((uploaded_handle, uploaded_node))
        except Exception:
            logger.exception("Could not create MEGA share link for %s", filename)
        return mega, folder_id, uploaded_handle, link

    def _apply_retention(self, mega, folder_id: str, *, keep_filename: str) -> tuple[int, str | None]:
        files = mega.get_files()
        archives = []
        for handle, node in files.items():
            if node.get("p") != folder_id or node.get("t") == 1:
                continue
            name = (node.get("a") or {}).get("n", "")
            match = _ARCHIVE_RE.fullmatch(name)
            if match:
                archives.append((match.group(1), name, handle))
        archives.sort(key=lambda item: item[0], reverse=True)
        keep_names = {name for _date, name, _handle in archives[: self.retention]}
        keep_names.add(keep_filename)
        deleted = 0
        errors = []
        for _date, name, handle in archives:
            if name in keep_names:
                continue
            try:
                mega.destroy(handle)
                deleted += 1
                logger.info("MEGA retention removed old archive %s", name)
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
                logger.exception("MEGA retention could not remove %s", name)
        return deleted, "; ".join(errors) if errors else None

    def _write_state(self, result: dict[str, Any]) -> None:
        if self.state_collection is None:
            logger.warning("MEGA backup status not persisted: MongoDB is not configured")
            return
        date_key = str(result.get("date") or datetime.now(IST).strftime("%Y%m%d"))
        document = dict(result)
        document["_id"] = date_key
        document["date"] = date_key
        try:
            self.state_collection.replace_one({"_id": date_key}, document, upsert=True)
        except Exception:
            logger.exception("Could not persist MEGA backup status for %s", date_key)

    def _notify(self, title: str, message: str) -> None:
        if self.telegram_sender is None:
            return
        try:
            self.telegram_sender(f"{title}\n{message}")
        except Exception:
            logger.exception("MEGA backup Telegram notification failed")

    def _notify_result(self, result: dict[str, Any]) -> None:
        status = result.get("status", "unknown")
        title = f"📦 <b>{html.escape(self.app_name)} MEGA backup {html.escape(status.upper())}</b>"
        lines = [
            f"Date: <code>{html.escape(str(result.get('date', '—')))}</code>",
            f"Status: <code>{html.escape(str(status))}</code>",
        ]
        for key, label in (
            ("remote_path", "MEGA path"), ("size_bytes", "Size bytes"),
            ("sha256", "SHA-256"), ("retention_deleted", "Old archives deleted"),
            ("retention_error", "Retention warning"), ("error", "Error"),
        ):
            if result.get(key) is not None:
                lines.append(f"{label}: <code>{html.escape(str(result[key]))}</code>")
        self._notify(title, "\n".join(lines))

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
