"""Official Upstox instrument-master downloader and atomic grouped-catalog publisher."""
from __future__ import annotations

import gzip
from contextlib import contextmanager
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TYPE_CHECKING
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.config import Settings
from app.services.instrument_store import InstrumentStore

if TYPE_CHECKING:
    from app.services.telegram_service import ProjectNotifier

logger = logging.getLogger(__name__)


@contextmanager
def _refresh_step(number: int, total: int, title: str):
    """Emit numbered instrument-master pipeline progress with duration and traceback."""
    started = time.monotonic()
    logger.info("INSTRUMENT MASTER STEP %02d/%02d STARTED | %s", number, total, title)
    try:
        yield
    except Exception:
        logger.exception(
            "INSTRUMENT MASTER STEP %02d/%02d FAILED | %s | elapsed=%.2fs",
            number, total, title, time.monotonic() - started,
        )
        raise
    else:
        logger.info(
            "INSTRUMENT MASTER STEP %02d/%02d COMPLETED | %s | elapsed=%.2fs",
            number, total, title, time.monotonic() - started,
        )


class RefreshConflict(RuntimeError):
    pass


class InstrumentMasterRefreshError(RuntimeError):
    pass


class UpstoxInstrumentMasterService:
    def __init__(self, config: Settings, instrument_store: InstrumentStore,
                 notifier: ProjectNotifier | None = None) -> None:
        self.config = config
        self.store = instrument_store
        self.notifier = notifier
        self.destination = config._resolve(config.instrument_master_dir)
        self._lock = threading.Lock()
        self._status: dict[str, Any] = {
            "job_name": "upstox-instrument-master", "state": "idle",
            "last_trigger": None, "last_started_at": None,
            "last_completed_at": None, "last_duration_seconds": None,
            "instrument_count": self.store.count(), "file_count": None,
            "destination": str(self.destination), "last_error": None,
        }

    def status(self) -> dict[str, Any]:
        return dict(self._status)

    def _notify(self, method: str, **kwargs: Any) -> None:
        if self.notifier is None:
            return
        try:
            getattr(self.notifier, method)(**kwargs)
        except Exception:
            logger.exception("Telegram notification failed method=%s", method)

    def refresh(self, trigger: str = "manual") -> dict[str, Any]:
        if trigger not in {"startup", "scheduled", "manual"}:
            raise ValueError("Unsupported refresh trigger")
        if not self._lock.acquire(blocking=False):
            raise RefreshConflict("An instrument-master refresh is already running")
        job_id = str(uuid.uuid4())
        started = time.monotonic()
        self._status.update(state="running", last_trigger=trigger,
                            last_started_at=datetime.now(timezone.utc).isoformat(),
                            last_error=None)
        logger.info("Upstox instrument-master refresh started trigger=%s job_id=%s url=%s",
                    trigger, job_id, self.config.instrument_master_url)
        self._notify("notify_instrument_refresh_started", trigger=trigger, job_id=job_id)
        stage: Path | None = None
        try:
            self.destination.parent.mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=f".{self.destination.name}.stage-",
                                          dir=self.destination.parent))
            gz_path, master_path = stage / "complete.json.gz", stage / "complete.json"
            with _refresh_step(1, 6, "Download official Upstox compressed instrument master"):
                downloaded = self._download(gz_path)

            with _refresh_step(2, 6, "Decompress and verify downloaded gzip payload"):
                expanded = self._decompress(gz_path, master_path)
                gz_path.unlink(missing_ok=True)

            with _refresh_step(3, 6, "Parse JSON and group valid instrument records"):
                try:
                    with master_path.open("r", encoding="utf-8") as handle:
                        payload = json.load(handle)
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise InstrumentMasterRefreshError(f"Downloaded feed is not valid UTF-8 JSON: {exc}") from exc
                if not isinstance(payload, list):
                    raise InstrumentMasterRefreshError("Upstox instrument master root must be a JSON array")
                logger.info("Instrument master source parsed records=%d", len(payload))
                grouped, valid_count, skipped, filtered = self._group_records(payload)
                minimum = self.config.instrument_master_min_records
                if valid_count < minimum:
                    raise InstrumentMasterRefreshError(
                        f"Only {valid_count} valid records found; minimum required is {minimum}")
                logger.info(
                    "Instrument grouping completed retained_records=%d filtered_records=%d "
                    "skipped_records=%d groups=%d minimum_required=%d",
                    valid_count, filtered, skipped, len(grouped), minimum,
                )

            with _refresh_step(4, 6, "Write grouped instrument JSON files to staging directory"):
                file_count = self._write_grouped(stage, grouped)
                logger.info("Grouped instrument files written files=%d instruments=%d",
                            file_count, valid_count)
                master_path.unlink(missing_ok=True)

            with _refresh_step(5, 6, "Validate staged catalog files and record counts"):
                self._validate_staging(stage, valid_count, file_count)

            with _refresh_step(6, 6, "Atomically publish catalog and reload InstrumentStore"):
                self._publish_and_reload(stage, minimum)
                stage = None
            duration = time.monotonic() - started
            count = self.store.count()
            result = {
                "job_id": job_id, "state": "success", "trigger": trigger,
                "instrument_count": count, "skipped_records": skipped,
                "filtered_records": filtered, "file_count": file_count, "downloaded_bytes": downloaded,
                "decompressed_bytes": expanded, "destination": str(self.destination),
                "duration_seconds": round(duration, 3),
            }
            self._status.update(state="success", last_completed_at=datetime.now(timezone.utc).isoformat(),
                                last_duration_seconds=round(duration, 3), instrument_count=count,
                                file_count=file_count, last_error=None)
            logger.info("Instrument master refreshed trigger=%s job_id=%s instruments=%d files=%d "
                        "skipped=%d filtered=%d downloaded=%d expanded=%d duration=%.2fs",
                        trigger, job_id, count, file_count, skipped, filtered, downloaded, expanded, duration)
            self._notify("notify_instrument_refresh_success", trigger=trigger,
                         job_id=job_id, result=result)
            return result
        except Exception as exc:
            duration = time.monotonic() - started
            message = str(exc)[:700] or type(exc).__name__
            self._status.update(state="failed", last_completed_at=datetime.now(timezone.utc).isoformat(),
                                last_duration_seconds=round(duration, 3), last_error=message,
                                instrument_count=self.store.count())
            logger.exception("Upstox instrument-master refresh failed trigger=%s job_id=%s; "
                             "last valid catalog remains active", trigger, job_id)
            self._notify("notify_instrument_refresh_failed", trigger=trigger, job_id=job_id,
                         duration_seconds=duration, error=message, retained_count=self.store.count())
            if isinstance(exc, (RefreshConflict, InstrumentMasterRefreshError)):
                raise
            raise InstrumentMasterRefreshError(message) from exc
        finally:
            if stage is not None and stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
            self._lock.release()

    def _download(self, target: Path) -> int:
        limit = self.config.instrument_master_max_download_mb * 1024 * 1024
        request = Request(self.config.instrument_master_url,
                          headers={"User-Agent": "RealTimeTradingSignal/1.0",
                                   "Accept": "application/gzip"}, method="GET")
        last_error: Exception | None = None
        for attempt in range(1, self.config.refresh_retries + 1):
            try:
                total = 0
                with urlopen(request, timeout=self.config.instrument_master_timeout_seconds) as response:
                    status = getattr(response, "status", 200)
                    if status != 200:
                        raise InstrumentMasterRefreshError(f"Upstox returned HTTP {status}")
                    length = response.headers.get("Content-Length")
                    if length and int(length) > limit:
                        raise InstrumentMasterRefreshError("Compressed feed exceeds configured size limit")
                    with target.open("wb") as output:
                        while True:
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            total += len(chunk)
                            if total > limit:
                                raise InstrumentMasterRefreshError("Compressed feed exceeded configured size limit")
                            output.write(chunk)
                if total <= 0:
                    raise InstrumentMasterRefreshError("Upstox returned an empty instrument master")
                logger.info("Downloaded Upstox feed bytes=%d attempt=%d", total, attempt)
                return total
            except (HTTPError, URLError, TimeoutError, OSError, ValueError,
                    InstrumentMasterRefreshError) as exc:
                last_error = exc
                logger.warning("Instrument download attempt=%d/%d failed type=%s error=%s",
                               attempt, self.config.refresh_retries, type(exc).__name__, exc)
                target.unlink(missing_ok=True)
                if attempt < self.config.refresh_retries:
                    time.sleep(self.config.retry_backoff_seconds * attempt)
        raise InstrumentMasterRefreshError(
            f"Unable to download Upstox feed after {self.config.refresh_retries} attempts: {last_error}"
        ) from last_error

    def _decompress(self, source_path: Path, target_path: Path) -> int:
        total = 0
        limit = self.config.instrument_master_max_expanded_mb * 1024 * 1024
        try:
            with gzip.open(source_path, "rb") as source, target_path.open("wb") as target:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limit:
                        raise InstrumentMasterRefreshError("Expanded JSON exceeds configured size limit")
                    target.write(chunk)
        except (OSError, EOFError) as exc:
            raise InstrumentMasterRefreshError(f"Gzip decompression failed: {exc}") from exc
        if total <= 0:
            raise InstrumentMasterRefreshError("Decompressed instrument master is empty")
        logger.info("Decompressed Upstox master bytes=%d", total)
        return total

    @staticmethod
    def _safe_component(value: Any) -> str:
        text = str(value or "UNKNOWN").strip().upper()
        return re.sub(r"[^A-Z0-9._-]+", "_", text).strip("._")[:120] or "UNKNOWN"

    @staticmethod
    def _expiry_date(value: Any) -> str:
        if value in (None, "", 0):
            return "NO_EXPIRY"
        try:
            numeric = float(value)
            if numeric > 0:
                return datetime.fromtimestamp(numeric / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OverflowError, OSError):
            pass
        try:
            return datetime.fromisoformat(str(value).strip().replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            return "NO_EXPIRY"

    def _group_records(self, payload: list[Any]):
        """
        Retain only BSE/NSE INDEX hierarchy records and every GLOBAL record.

        Filtering happens before grouping/writing, so excluded exchange
        segments never enter the staging directory. GLOBAL is deliberately
        exempt from category filtering to preserve its existing catalog.
        """
        grouped: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
        valid = skipped = filtered = 0
        for item in payload:
            if not isinstance(item, dict):
                skipped += 1
                continue
            record = dict(item)
            key = record.get("instrument_key")
            if not isinstance(key, str) or not key.strip():
                skipped += 1
                continue

            exchange = self._safe_component(record.get("exchange"))
            utype = self._safe_component(
                record.get("underlying_type") or record.get("asset_type")
            )

            # Keep the complete GLOBAL hierarchy untouched. For domestic
            # exchanges, only records whose generated folder is INDEX remain.
            # All other exchanges (including MCX) and BSE/NSE non-index
            # categories are excluded before any JSON file is written.
            keep_record = (
                exchange == "GLOBAL"
                or (exchange in {"BSE", "NSE"} and utype == "INDEX")
            )
            if not keep_record:
                filtered += 1
                continue

            symbol = self._safe_component(
                record.get("underlying_symbol")
                or record.get("asset_symbol")
                or record.get("name")
            )
            expiry_value = record.get("expiry")
            expiry = self._expiry_date(expiry_value)
            itype = self._safe_component(record.get("instrument_type"))
            if expiry != "NO_EXPIRY":
                record["expiry_date"] = expiry
                record["expiry_timestamp"] = expiry_value
                record["expiry"] = expiry
            record.setdefault("trading_symbol", record.get("tradingsymbol") or record.get("name"))
            record.setdefault("underlying", record.get("underlying_symbol") or record.get("asset_symbol") or record.get("name"))
            record.setdefault("strike_type", record.get("option_type") or record.get("instrument_type"))
            grouped[(exchange, utype, symbol, expiry, itype)].append(record)
            valid += 1
        if not grouped:
            raise InstrumentMasterRefreshError(
                "No supported instrument records found (expected BSE/NSE INDEX or GLOBAL records)"
            )
        return grouped, valid, skipped, filtered

    @staticmethod
    def _write_grouped(stage: Path, grouped: dict) -> int:
        count = 0
        for (exchange, utype, symbol, expiry, itype), records in grouped.items():
            target = stage / exchange / utype / symbol / expiry / f"{itype}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(".json.tmp")
            with temp.open("w", encoding="utf-8") as handle:
                json.dump(records, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            temp.replace(target)
            count += 1
        return count

    def _validate_staging(self, stage: Path, expected: int, expected_files: int) -> None:
        files = [p for p in stage.rglob("*.json") if p.is_file()]
        if len(files) != expected_files or not files:
            raise InstrumentMasterRefreshError(
                f"Staging file count mismatch expected={expected_files} actual={len(files)}")
        total = 0
        for path in files:
            relative_parts = path.relative_to(stage).parts
            exchange = relative_parts[0].upper() if relative_parts else ""
            category = relative_parts[1].upper() if len(relative_parts) > 1 else ""
            if exchange in {"BSE", "NSE"} and category != "INDEX":
                raise InstrumentMasterRefreshError(
                    f"Staging contains a non-index {exchange} catalog path: {path.relative_to(stage)}"
                )
            if exchange not in {"BSE", "NSE", "GLOBAL"}:
                raise InstrumentMasterRefreshError(
                    f"Staging contains a disallowed exchange catalog path: {path.relative_to(stage)}"
                )
            try:
                records = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise InstrumentMasterRefreshError(f"Invalid grouped JSON {path}: {exc}") from exc
            if not isinstance(records, list) or not records or any(
                not isinstance(row, dict) or not row.get("instrument_key") for row in records
            ):
                raise InstrumentMasterRefreshError(f"Invalid grouped instrument records in {path}")
            total += len(records)
        if total != expected:
            raise InstrumentMasterRefreshError(f"Staging record count mismatch expected={expected} actual={total}")
        logger.info("Validated staged catalog instruments=%d grouped_files=%d", total, len(files))

    def _publish_and_reload(self, stage: Path, minimum_count: int) -> None:
        backup = self.destination.with_name(f".{self.destination.name}.previous")
        if backup.exists():
            shutil.rmtree(backup)
        moved_old = False
        try:
            if self.destination.exists():
                self.destination.replace(backup)
                moved_old = True
            stage.replace(self.destination)
            self.store.reload()
            if self.store.count() < minimum_count:
                raise InstrumentMasterRefreshError(
                    f"Reloaded instrument count {self.store.count()} is below {minimum_count}")
        except Exception:
            if self.destination.exists():
                shutil.rmtree(self.destination, ignore_errors=True)
            if moved_old and backup.exists():
                backup.replace(self.destination)
                self.store.reload()
                logger.warning("Restored previous instrument catalog after failed publish/reload")
            raise
        else:
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
            logger.info("Published instrument catalog path=%s instruments=%d",
                        self.destination, self.store.count())
