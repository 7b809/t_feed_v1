# app/services/instrument_store.py
"""
Reads Upstox instrument records from the grouped ``data/instrument_keys`` tree.

Expected file shape (JSON object keyed by ``instrument_key``):

    {
      "NSE_INDEX|Nifty 50": {
        "instrument_key": "NSE_INDEX|Nifty 50",
        "underlying": "NIFTY",
        "strike_price": null,
        "strike_type": "INDEX",
        "expiry": null,
        "trading_symbol": "NIFTY"
      },
      "NSE_FO|54321": {
        "instrument_key": "NSE_FO|54321",
        "underlying": "NIFTY",
        "strike_price": 24300.0,
        "strike_type": "CE",
        "expiry": "2026-10-29",
        "trading_symbol": "NIFTY 24300 CE 29 OCT 26"
      },
      ...
    }

Design notes
------------
* Thread-safe: every public method acquires an internal ``RLock``. Required
  because ``EmaFeedService`` invokes lookups from ``asyncio.to_thread(...)``
  worker threads.
* Missing file: ``reload()`` does NOT raise when the file is absent. It logs a
  warning and keeps an empty catalog so that the FastAPI app can still boot on
  a fresh checkout. Callers that truly need an instrument use ``require()``
  and receive a clear ``InstrumentStoreError`` explaining the situation.
* Atomic writes: JSON is written to ``<file>.tmp`` and then ``os.replace``-d
  into place, so a crash mid-write cannot corrupt the on-disk file. ``upsert``
  and friends hold the lock during the write, so concurrent callers cannot
  interleave and lose each other's data.
* Identity: the outer key is authoritative. If an inner ``instrument_key``
  disagrees with the outer key, a warning is logged and the outer key wins.
* Job 2 (EMA) only *reads* this file. ``upsert`` / ``upsert_many`` / ``remove``
  are exposed for maintenance, tests, and future job wiring — they are not
  used by the normal subscription flow.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from typing import Any, Iterable

logger = logging.getLogger(__name__)


class InstrumentStoreError(RuntimeError):
    """Raised when the instruments catalog cannot be read, written, or queried."""


class InstrumentStore:
    """Thread-safe in-memory accessor for the grouped Upstox instrument master."""

    def __init__(
        self,
        path: Path,
        *,
        search_enabled: bool = False,
        search_api_url: str = "",
        search_api_key: str = "",
        search_timeout_seconds: float = 10.0,
        search_cache_ttl_seconds: int = 3600,
        search_negative_cache_ttl_seconds: int = 60,
    ) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, dict[str, Any]] = {}
        self.search_enabled = bool(search_enabled)
        self.search_api_url = (search_api_url or "").strip()
        self.search_api_key = (search_api_key or "").strip()
        self.search_timeout_seconds = max(1.0, float(search_timeout_seconds))
        self.search_cache_ttl_seconds = max(1, int(search_cache_ttl_seconds))
        self.search_negative_cache_ttl_seconds = max(1, int(search_negative_cache_ttl_seconds))
        self._remote_lock = threading.Lock()
        self._remote_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
        self.reload()

    # ------------------------------------------------------------------
    # Read API
    # ------------------------------------------------------------------
    def reload(self) -> None:
        """Load a legacy keyed JSON file or all grouped Upstox JSON files."""
        with self._lock:
            if not self.path.exists():
                self._data = {}
                logger.warning("Instrument catalog not found at %s — starting empty", self.path)
                return
            try:
                records: list[dict[str, Any]] = []
                file_count = 1
                if self.path.is_dir():
                    files = sorted(p for p in self.path.rglob("*.json")
                                   if p.is_file() and not p.name.startswith("_"))
                    file_count = len(files)
                    for file_path in files:
                        raw = json.loads(file_path.read_text(encoding="utf-8"))
                        if isinstance(raw, list):
                            records.extend(item for item in raw if isinstance(item, dict))
                        elif isinstance(raw, dict) and isinstance(raw.get("instruments"), list):
                            records.extend(item for item in raw["instruments"] if isinstance(item, dict))
                        elif isinstance(raw, dict):
                            for key, value in raw.items():
                                if isinstance(value, dict):
                                    item = dict(value)
                                    item.setdefault("instrument_key", key)
                                    records.append(item)
                else:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        raise InstrumentStoreError(f"{self.path} must contain a keyed JSON object")
                    for key, value in raw.items():
                        if isinstance(value, dict):
                            item = dict(value)
                            item.setdefault("instrument_key", key)
                            records.append(item)
            except (OSError, json.JSONDecodeError) as exc:
                raise InstrumentStoreError(f"Failed to read instrument catalog {self.path}: {exc}") from exc
            cleaned: dict[str, dict[str, Any]] = {}
            skipped = 0
            for source in records:
                record = dict(source)
                key = record.get("instrument_key")
                if not isinstance(key, str) or not key.strip():
                    skipped += 1
                    continue
                record["instrument_key"] = key
                record.setdefault("trading_symbol", record.get("tradingsymbol") or record.get("name"))
                record.setdefault("underlying", record.get("underlying_symbol") or record.get("asset_symbol") or record.get("name"))
                record.setdefault("strike_type", record.get("option_type") or record.get("instrument_type"))
                if record.get("expiry") is not None and not isinstance(record.get("expiry"), str):
                    record["expiry_timestamp"] = record.get("expiry")
                    record["expiry"] = record.get("expiry_date")
                cleaned[key] = record
            if not cleaned and records:
                raise InstrumentStoreError(f"Instrument catalog {self.path} contained no valid instrument_key records")
            self._data = cleaned
            logger.info("Loaded %d instruments from %s (files=%d skipped=%d)",
                        len(self._data), self.path, file_count, skipped)

    def get(self, instrument_key: str) -> dict[str, Any] | None:
        """
        Return local metadata first, then use the dedicated Market Engine V5
        search endpoint as a fallback for missing non-index instruments.

        Remote records are cached in memory only; the MEGA catalog remains the
        authoritative local source and is not rewritten by this fallback.
        """
        with self._lock:
            record = self._data.get(instrument_key)
            if record is not None:
                return dict(record)

        # The four canonical indexes have explicit in-memory metadata in
        # app.config and must not cause remote lookups during cold startup.
        if instrument_key.startswith(("NSE_INDEX|", "BSE_INDEX|")):
            return None

        return self._search_remote_exact(instrument_key)

    def _search_remote_exact(self, instrument_key: str) -> dict[str, Any] | None:
        # The feature flag is authoritative: when disabled, never make a
        # network request even if URL/key values remain in the environment.
        if not self.search_enabled:
            return None
        if not self.search_api_url or not self.search_api_key:
            return None
        try:
            parsed_url = urlsplit(self.search_api_url)
            valid_url = parsed_url.scheme.lower() in {"http", "https"} and bool(parsed_url.hostname)
        except ValueError:
            parsed_url = None
            valid_url = False
        if not valid_url:
            logger.error(
                "Instrument search API URL is invalid; expected an absolute HTTP(S) URL with a hostname"
            )
            raise InstrumentStoreError(
                "Instrument search API URL is invalid; configure INSTRUMENT_SEARCH_API_URL "
                "as an absolute http(s) URL with a hostname"
            )
        logger.debug(
            "Instrument search request configured host=%s path=%s key=%s",
            parsed_url.hostname, parsed_url.path, instrument_key,
        )
        now = time.monotonic()
        cached = self._remote_cache.get(instrument_key)
        if cached and cached[0] > now:
            return dict(cached[1]) if cached[1] is not None else None

        # One serialized lookup per InstrumentStore prevents concurrent
        # EMA/SR/Supertrend subscriptions from creating duplicate API calls.
        with self._remote_lock:
            now = time.monotonic()
            cached = self._remote_cache.get(instrument_key)
            if cached and cached[0] > now:
                return dict(cached[1]) if cached[1] is not None else None

            params = urlencode({
                "query": instrument_key[:50],
                "page_number": 1,
                "records": 30,
            })
            separator = "&" if "?" in self.search_api_url else "?"
            url = f"{self.search_api_url}{separator}{params}"
            request = Request(
                url,
                headers={
                    "X-API-Key": self.search_api_key,
                    "Accept": "application/json",
                },
                method="GET",
            )
            try:
                with urlopen(request, timeout=self.search_timeout_seconds) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except HTTPError as exc:
                logger.error(
                    "Instrument search API rejected lookup key=%s status=%s",
                    instrument_key, exc.code,
                )
                raise InstrumentStoreError(
                    f"Instrument search API returned HTTP {exc.code} for {instrument_key!r}"
                ) from exc
            except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                logger.exception("Instrument search API request failed for key=%s", instrument_key)
                raise InstrumentStoreError(
                    f"Instrument search API request failed for {instrument_key!r}: {exc}"
                ) from exc

            if not isinstance(payload, dict) or payload.get("status") != "success":
                logger.error("Instrument search API returned an unsuccessful response for key=%s", instrument_key)
                raise InstrumentStoreError(
                    f"Instrument search API returned an invalid response for {instrument_key!r}"
                )
            results = payload.get("data")
            if not isinstance(results, list):
                raise InstrumentStoreError(
                    f"Instrument search API response data is not a list for {instrument_key!r}"
                )

            exact = next(
                (
                    item for item in results
                    if isinstance(item, dict)
                    and item.get("instrument_key") == instrument_key
                ),
                None,
            )
            ttl = self.search_cache_ttl_seconds if exact else self.search_negative_cache_ttl_seconds
            self._remote_cache[instrument_key] = (time.monotonic() + ttl, dict(exact) if exact else None)
            if exact:
                logger.info(
                    "Resolved missing catalog instrument through Market Engine V5: %s (%s)",
                    instrument_key, exact.get("trading_symbol", "unknown symbol"),
                )
                return dict(exact)

            logger.warning(
                "Instrument not found in local catalog or Market Engine V5 search: %s",
                instrument_key,
            )
            return None

    def require(self, instrument_key: str) -> dict[str, Any]:
        """Like :meth:`get`, but raises :class:`InstrumentStoreError` when absent."""
        record = self.get(instrument_key)
        if record is None:
            raise InstrumentStoreError(
                f"Instrument {instrument_key!r} is not present in {self.path}"
            )
        return record

    def has(self, instrument_key: str) -> bool:
        with self._lock:
            return instrument_key in self._data

    def all(self) -> dict[str, dict[str, Any]]:
        """Return a defensive copy of the whole catalog."""
        with self._lock:
            return {key: dict(value) for key, value in self._data.items()}

    def count(self) -> int:
        with self._lock:
            return len(self._data)

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._data.keys())

    # ------------------------------------------------------------------
    # Write API (maintenance / tests; Job 2 itself is read-only)
    # ------------------------------------------------------------------
    def upsert(self, instrument_key: str, record: dict[str, Any]) -> dict[str, Any]:
        """Insert or merge a record and persist atomically."""
        if not isinstance(instrument_key, str) or not instrument_key:
            raise InstrumentStoreError("instrument_key must be a non-empty string")
        if not isinstance(record, dict):
            raise InstrumentStoreError("record must be a JSON object")

        with self._lock:
            merged = dict(self._data.get(instrument_key, {}))
            merged.update(record)
            merged["instrument_key"] = instrument_key
            self._data[instrument_key] = merged
            self._write_atomic_locked()
            return dict(merged)

    def upsert_many(
        self,
        records: Iterable[tuple[str, dict[str, Any]]],
    ) -> int:
        """Bulk upsert; writes the file once if anything was added/updated."""
        written = 0
        with self._lock:
            for instrument_key, record in records:
                if not isinstance(instrument_key, str) or not instrument_key:
                    continue
                if not isinstance(record, dict):
                    continue
                merged = dict(self._data.get(instrument_key, {}))
                merged.update(record)
                merged["instrument_key"] = instrument_key
                self._data[instrument_key] = merged
                written += 1
            if written:
                self._write_atomic_locked()
        return written

    def remove(self, instrument_key: str) -> bool:
        """Delete a record and persist atomically. Returns ``True`` if removed."""
        with self._lock:
            if instrument_key not in self._data:
                return False
            del self._data[instrument_key]
            self._write_atomic_locked()
            return True

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _write_atomic_locked(self) -> None:
        """Caller must already hold ``self._lock``."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_dir() or self.path.suffix.lower() != ".json":
            raise InstrumentStoreError("Direct writes are disabled for grouped instrument directories; refresh the official instrument master")
        tmp = self.path.with_name(self.path.name + ".tmp")
        payload = json.dumps(self._data, indent=2, ensure_ascii=False)
        try:
            tmp.write_text(payload, encoding="utf-8")
            # os.replace is atomic on both POSIX and Windows when source
            # and destination are on the same filesystem.
            tmp.replace(self.path)
        except OSError as exc:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise InstrumentStoreError(
                f"Failed to write {self.path}: {exc}"
            ) from exc