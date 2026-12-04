"""Non-destructive daily MEGA snapshot with verified upload and session cleanup.

The complete data/ tree is archived to backups/YYYYMMDD_data.zip. Only after
MEGA confirms the exact remote filename and byte size do we remove records
belonging to that market date from data/live_feed. Historical candles,
instrument manifests, other dates, and unrelated application state survive.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pymongo import MongoClient

from core import config
from core.logger import get_logger

if TYPE_CHECKING:  # pragma: no cover
    from mega_sdk import Mega

logger = get_logger(__file__)


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(config.MARKET_TIMEZONE)
    except Exception:
        return ZoneInfo("Asia/Kolkata")


def _now() -> datetime:
    return datetime.now(_tz())


def _date_iso() -> str:
    return _now().date().isoformat()


def _date_compact() -> str:
    return _now().strftime("%Y%m%d")


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _record_date(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        # ISO timestamp, with or without timezone.
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except (TypeError, ValueError):
        return text[:10] if len(text) >= 10 else None


class DailyBackupService:
    """Create, verify, record, then clean only the backed-up market session."""

    def __init__(self) -> None:
        self._client: MongoClient | None = None
        self._lock = threading.Lock()
        self._last_status: dict[str, Any] = {"status": "never"}

    def _mongo(self) -> MongoClient:
        if self._client is None:
            if not config.MONGO_URI:
                raise RuntimeError("MONGO_URL is required for backup status tracking")
            self._client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
        return self._client

    def _state_collection(self):
        return self._mongo()[config.DAILY_BACKUP_MONGO_DB][
            config.DAILY_BACKUP_STATE_COLLECTION
        ]

    def _write_state(self, state: dict[str, Any]) -> bool:
        try:
            self._state_collection().replace_one(
                {"_id": state["_id"]}, state, upsert=True
            )
            return True
        except Exception:
            logger.exception("[daily-backup] Mongo state write failed")
            return False

    def _write_receipt(self, staging: Path, state: dict[str, Any]) -> Path:
        receipt = staging / f"{state['date_compact']}_backup_receipt.json"
        temp = receipt.with_suffix(".json.tmp")
        temp.write_text(
            json.dumps(state, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        os.replace(temp, receipt)
        return receipt

    def _build_archive(self, source: Path, archive: Path) -> tuple[int, int, str]:
        if not source.is_dir():
            raise RuntimeError(f"Backup source directory does not exist: {source}")
        source_resolved = source.resolve()
        archive.parent.mkdir(parents=True, exist_ok=True)
        temp_archive = archive.with_suffix(archive.suffix + ".tmp")
        file_count = 0
        try:
            with zipfile.ZipFile(
                temp_archive, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
            ) as zf:
                for current_root, dirs, files in os.walk(source_resolved, followlinks=False):
                    current = Path(current_root)
                    dirs[:] = [
                        name for name in dirs
                        if not (current / name).is_symlink()
                    ]
                    for name in files:
                        path = current / name
                        if path.is_symlink() or path == archive or path == temp_archive:
                            continue
                        try:
                            relative = path.relative_to(source_resolved)
                            zf.write(path, arcname=str(relative))
                            file_count += 1
                        except (OSError, ValueError):
                            logger.exception("[daily-backup] could not archive %s", path)
                            raise
            with zipfile.ZipFile(temp_archive, "r") as check:
                corrupt = check.testzip()
                if corrupt:
                    raise RuntimeError(f"ZIP integrity check failed at {corrupt}")
            os.replace(temp_archive, archive)
        finally:
            temp_archive.unlink(missing_ok=True)
        size = archive.stat().st_size
        return file_count, size, _sha256(archive)

    def _login(self) -> "Mega":
        try:
            from mega_sdk import Mega
        except ImportError as exc:
            raise RuntimeError("Install mega-sdk>=0.1.1 to enable MEGA backups") from exc
        email = (config.MEGA_EMAIL or "").strip()
        password = (config.MEGA_PASSWORD or "").strip()
        if not email or not password:
            raise RuntimeError("MEGA_EMAIL and MEGA_PASSWORD must be configured")
        client = Mega()
        client.login(email, password)
        client.get_files()
        return client

    @staticmethod
    def _find_folder(files: dict[str, Any], parent: str, name: str) -> str | None:
        for handle, node in files.items():
            if node.get("p") == parent and node.get("t") == 1:
                if (node.get("a") or {}).get("n") == name:
                    return handle
        return None

    def _ensure_remote_folder(self, mega: "Mega", name: str) -> str:
        files = mega.get_files()
        folder_id = self._find_folder(files, mega.root_id, name)
        if folder_id:
            return folder_id
        created = mega.create_folder_at(name, mega.root_id)
        logger.info("[daily-backup] created MEGA folder %s", name)
        return created

    @staticmethod
    def _find_remote_file(
        files: dict[str, Any], folder_id: str, filename: str
    ) -> tuple[str, dict[str, Any]] | None:
        for handle, node in files.items():
            if node.get("p") == folder_id and node.get("t") == 0:
                if (node.get("a") or {}).get("n") == filename:
                    return handle, node
        return None

    def _remove_remote_file(self, mega: "Mega", handle: str) -> None:
        try:
            mega.destroy(handle)
        except Exception:
            logger.exception("[daily-backup] MEGA destroy failed for old same-date archive")
            mega.delete(handle)
            mega.empty_trash()

    def _upload_and_verify(
        self, mega: "Mega", archive: Path, folder_id: str, filename: str, size: int
    ) -> tuple[str | None, str]:
        # Preserve an existing same-date archive until the replacement has
        # been uploaded and verified. MEGA permits duplicate names; identify
        # the newly-created node by its handle, then retire old same-date nodes.
        before = mega.get_files()
        old_handles = {
            handle for handle, node in before.items()
            if node.get("p") == folder_id and node.get("t") == 0
            and (node.get("a") or {}).get("n") == filename
        }

        mega.upload(str(archive), dest=folder_id, dest_filename=filename)
        files = mega.get_files()
        candidates = [
            (handle, node) for handle, node in files.items()
            if node.get("p") == folder_id and node.get("t") == 0
            and (node.get("a") or {}).get("n") == filename
            and int(node.get("s") or 0) == size
            and (not old_handles or handle not in old_handles)
        ]
        if not candidates:
            raise RuntimeError(
                f"MEGA verification failed for {filename}: newly uploaded "
                "node with matching filename and size was not found"
            )
        handle, node = candidates[-1]
        remote_size = int(node.get("s") or 0)
        if remote_size != size:
            raise RuntimeError(
                f"MEGA size mismatch for {filename}: local={size}, remote={remote_size}"
            )
        # Only now is it safe to remove previous versions for this date.
        for old_handle in old_handles:
            if old_handle != handle:
                self._remove_remote_file(mega, old_handle)
        link = None
        try:
            link = mega.get_link((handle, node))
        except Exception:
            logger.warning("[daily-backup] public link generation failed", exc_info=True)
        return link, f"{config.MEGA_BACKUP_ROOT}/{filename}"

    def _cleanup_session_data(self, data_root: Path, session_date: str) -> dict[str, Any]:
        """Remove only target-date feed rows and target-date recovery sidecars."""
        feed_root = data_root / "live_feed"
        result = {"enabled": True, "removed_records": 0, "updated_files": 0,
                  "removed_sidecars": 0, "errors": []}
        if not feed_root.exists():
            result["message"] = "data/live_feed does not exist"
            result["status"] = "completed"
            return result

        # Working-minute sidecars are disposable only when their explicit
        # session_date matches the date whose complete snapshot was verified.
        for sidecar in feed_root.rglob("*.state.json"):
            try:
                payload = json.loads(sidecar.read_text(encoding="utf-8"))
                working = payload.get("working_minute") or {}
                if str(working.get("session_date") or "") == session_date:
                    sidecar.unlink()
                    result["removed_sidecars"] += 1
            except Exception as exc:
                result["errors"].append(f"{sidecar}: {type(exc).__name__}: {exc}")
                logger.exception("[daily-backup] sidecar cleanup failed: %s", sidecar)

        list_keys = {"candles", "ticks", "records", "snapshots", "market_data"}
        date_keys = ("minute_ts", "timestamp", "ts", "datetime", "created_at", "date")

        def strip_session_rows(value: Any) -> tuple[Any, int]:
            removed = 0
            if isinstance(value, dict):
                updated = {}
                for key, child in value.items():
                    if key in list_keys and isinstance(child, list):
                        kept = []
                        for item in child:
                            item_date = None
                            if isinstance(item, dict):
                                for date_key in date_keys:
                                    if date_key in item:
                                        item_date = _record_date(item.get(date_key))
                                        if item_date:
                                            break
                            if item_date == session_date:
                                removed += 1
                                continue
                            cleaned, count = strip_session_rows(item)
                            removed += count
                            kept.append(cleaned)
                        updated[key] = kept
                    else:
                        cleaned, count = strip_session_rows(child)
                        removed += count
                        updated[key] = cleaned
                return updated, removed
            if isinstance(value, list):
                cleaned = []
                for item in value:
                    child, count = strip_session_rows(item)
                    removed += count
                    cleaned.append(child)
                return cleaned, removed
            return value, 0

        for json_file in feed_root.rglob("*.json"):
            if json_file.name.endswith(".state.json") or json_file.name == "instruments.json":
                continue
            try:
                original = json.loads(json_file.read_text(encoding="utf-8"))
                cleaned, removed = strip_session_rows(original)
                if removed:
                    temp = json_file.with_suffix(json_file.suffix + ".cleanup.tmp")
                    temp.write_text(
                        json.dumps(cleaned, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    os.replace(temp, json_file)
                    result["removed_records"] += removed
                    result["updated_files"] += 1
            except Exception as exc:
                result["errors"].append(f"{json_file}: {type(exc).__name__}: {exc}")
                logger.exception("[daily-backup] feed data cleanup failed: %s", json_file)

        result["status"] = "completed" if not result["errors"] else "partial"
        logger.info(
            "[daily-backup] session cleanup date=%s records=%d files=%d sidecars=%d errors=%d",
            session_date, result["removed_records"], result["updated_files"],
            result["removed_sidecars"], len(result["errors"]),
        )
        return result

    def run(self, reason: str = "scheduled") -> dict[str, Any]:
        if not config.DAILY_BACKUP_ENABLED or not config.MEGA_ENABLED:
            return self._record({
                "status": "disabled", "reason": reason,
                "message": "Enable DAILY_BACKUP_ENABLED and MEGA_ENABLED in .env",
            })
        if not self._lock.acquire(blocking=False):
            return self._record({"status": "already_running", "reason": reason})

        try:
            now = _now()
            date_iso = now.date().isoformat()
            date_compact = now.strftime("%Y%m%d")
            filename = f"{date_compact}_data.zip"
            source = Path(config.LIVE_DATA_DIR).resolve()
            staging = Path(config.DAILY_BACKUP_STAGING_DIR)
            if not staging.is_absolute():
                staging = Path(config.PROJECT_ROOT) / staging
            staging = staging.resolve()
            try:
                staging.relative_to(source)
            except ValueError:
                pass
            else:
                raise RuntimeError("DAILY_BACKUP_STAGING_DIR must be outside data/")
            archive = staging / filename
            root_folder = config.MEGA_BACKUP_ROOT or "engine_v5"

            logger.info(
                "[daily-backup] START date=%s source=%s archive=%s remote=%s/%s",
                date_iso, source, archive, root_folder, filename,
            )
            staging.mkdir(parents=True, exist_ok=True)
            file_count, size, digest = self._build_archive(source, archive)
            if file_count <= 0:
                raise RuntimeError("data/ contains no files; refusing empty backup")

            mega = self._login()
            folder_id = self._ensure_remote_folder(mega, root_folder)
            link, remote_path = self._upload_and_verify(
                mega, archive, folder_id, filename, size
            )

            state: dict[str, Any] = {
                "_id": date_iso,
                "date": date_iso,
                "date_compact": date_compact,
                "status": "uploaded_verified",
                "run_reason": reason,
                "source": "data/",
                "staging_archive": str(archive),
                "root_folder": root_folder,
                "filename": filename,
                "remote_path": remote_path,
                "mega_link": link,
                "file_count": file_count,
                "size_bytes": size,
                "size_human": _human_size(size),
                "sha256": digest,
                "upload_verified": True,
                "verification": {"filename": filename, "size_bytes": size,
                                 "local_sha256": digest},
                "updated_at": datetime.now(timezone.utc),
                "updated_at_ist": now.isoformat(),
                "cleanup": {"status": "pending"},
                "error": None,
            }
            # Persist the verified receipt before any destructive local action.
            receipt = self._write_receipt(staging, state)
            state["local_receipt"] = str(receipt)
            mongo_saved = self._write_state(state)

            if getattr(config, "DAILY_BACKUP_CLEANUP_SESSION_DATA", True):
                cleanup = self._cleanup_session_data(source, date_iso)
            else:
                cleanup = {"enabled": False, "status": "disabled"}
            state["cleanup"] = cleanup
            state["status"] = (
                "uploaded" if cleanup.get("status") in {"completed", "disabled"}
                else "uploaded_cleanup_partial"
            )
            state["updated_at"] = datetime.now(timezone.utc)
            state["updated_at_ist"] = _now().isoformat()
            state["mongo_state_saved"] = mongo_saved
            self._write_receipt(staging, state)
            self._write_state(state)

            summary = {
                "status": state["status"], "date": date_iso,
                "root_folder": root_folder, "filename": filename,
                "remote_path": remote_path, "mega_link": link,
                "file_count": file_count, "size_bytes": size,
                "total_size_human": _human_size(size), "sha256": digest,
                "upload_verified": True, "cleanup": cleanup,
                "local_archive": str(archive), "local_receipt": str(receipt),
            }
            logger.info(
                "[daily-backup] COMPLETE status=%s file=%s size=%s sha256=%s cleanup=%s",
                summary["status"], filename, _human_size(size), digest,
                cleanup.get("status"),
            )
            return self._record(summary)

        except Exception as exc:
            logger.exception("[daily-backup] run failed; source data retained")
            date_iso = _date_iso()
            state = {
                "_id": date_iso, "date": date_iso, "status": "failed",
                "run_reason": reason, "root_folder": config.MEGA_BACKUP_ROOT,
                "upload_verified": False, "error": f"{type(exc).__name__}: {exc}",
                "updated_at": datetime.now(timezone.utc),
                "updated_at_ist": _now().isoformat(),
            }
            try:
                staging = Path(config.DAILY_BACKUP_STAGING_DIR)
                if not staging.is_absolute():
                    staging = Path(config.PROJECT_ROOT) / staging
                staging.mkdir(parents=True, exist_ok=True)
                self._write_receipt(staging, {
                    **state, "date_compact": _now().strftime("%Y%m%d")
                })
            except Exception:
                logger.exception("[daily-backup] failed writing local failure receipt")
            self._write_state(state)
            return self._record({
                "status": "failed", "date": date_iso,
                "error": state["error"], "source_retained": True,
            })
        finally:
            self._lock.release()

    def get_recent_history(self, days: int | None = None) -> list[dict[str, Any]]:
        try:
            cursor = self._state_collection().find().sort("_id", -1).limit(
                days or config.DAILY_BACKUP_STATE_DAYS
            )
            output = []
            for doc in cursor:
                doc["_id"] = str(doc["_id"])
                if isinstance(doc.get("updated_at"), datetime):
                    doc["updated_at"] = doc["updated_at"].isoformat()
                output.append(doc)
            return output
        except Exception:
            logger.exception("[daily-backup] failed reading backup history")
            return []

    def last_status(self) -> dict[str, Any]:
        return dict(self._last_status)

    def _record(self, status: dict[str, Any]) -> dict[str, Any]:
        status.setdefault("ran_at", datetime.now(timezone.utc).isoformat())
        self._last_status = status
        return status


daily_backup_service = DailyBackupService()
