"""Normalize and persist TradingView webhook events.

One daily MongoDB document and one daily JSON file are maintained per bucket.
Processed events are grouped by tag_id and appended atomically to that signal's
history; unprocessed events are kept in a separate quarantine event list.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
_TAG_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_TAG_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})-")
_FILE_LOCK = threading.RLock()


class WebhookValidationError(ValueError):
    """Payload is valid JSON but cannot be normalized as a supported event."""


class WebhookStorageError(RuntimeError):
    """A persistence destination failed."""


def _json_safe(value: Any) -> Any:
    """Convert values to JSON/BSON-friendly primitives without losing payload keys."""
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _valid_date(value: Any) -> str | None:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        return None
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None
    return value


def _calculate_pair_monitor_target(entry_price: Any) -> float | None:
    """Mirror Pine f_calcExitTargetBase() for Pair Monitor entry prices."""
    if entry_price is None:
        return None
    if isinstance(entry_price, bool):
        raise WebhookValidationError("pair monitor entry_price must be numeric or null")
    try:
        price = float(entry_price)
    except (TypeError, ValueError):
        raise WebhookValidationError("pair monitor entry_price must be numeric or null")
    if not __import__("math").isfinite(price):
        raise WebhookValidationError("pair monitor entry_price must be finite")
    if price <= 120.0:
        return price + 40.0
    if price <= 200.0:
        return price + 50.0
    return price + 60.0


def _date_from_tag(tag_id: Any) -> str | None:
    if not isinstance(tag_id, str):
        return None
    match = _DATE_TAG_RE.match(tag_id)
    if not match:
        return None
    return _valid_date(f"{match.group(1)}-{match.group(2)}-{match.group(3)}")


def normalize_payload(payload: Mapping[str, Any], received_at: datetime | None = None,
                       timezone_name: str = "Asia/Kolkata") -> dict[str, Any]:
    """Identify supported Pine payload shapes and normalize them for persistence."""
    if not isinstance(payload, Mapping):
        raise WebhookValidationError("JSON payload must be an object")

    received = received_at or datetime.now(timezone.utc)
    if received.tzinfo is None:
        received = received.replace(tzinfo=timezone.utc)
    received_text = received.astimezone(timezone.utc).isoformat()
    webhook_type = payload.get("webhook_type")
    meta = payload.get("meta") if isinstance(payload.get("meta"), Mapping) else {}
    tag_id = None
    storage_bucket = "processed"

    if webhook_type == "supertrend_webhook":
        event_type = "supertrend"
        tag_id = payload.get("tag_id")
    elif webhook_type == "xm_levels_webhook":
        event_type = "xm_levels"
        tag_id = payload.get("tag_id")
    elif payload.get("exit") is True:
        event_type = "exit"
        tag_id = payload.get("tagid")
    elif "is_valid" in payload and "datetime_ist" in payload and "date" in payload:
        validity = str(payload.get("is_valid")).strip().lower()
        if validity not in {"yes", "no"}:
            raise WebhookValidationError("pair monitor is_valid must be 'yes' or 'no'")
        event_type = "pair_monitor_signal" if validity == "yes" else "pair_monitor_no_match"
        storage_bucket = "processed" if validity == "yes" else "processed_events"
    else:
        raise WebhookValidationError("unsupported webhook payload shape")

    if event_type in {"supertrend", "xm_levels", "exit"}:
        if not isinstance(tag_id, str) or not _TAG_RE.fullmatch(tag_id):
            raise WebhookValidationError("missing or invalid tag_id/tagid")

    event_date = (
        _valid_date(payload.get("date")) if event_type.startswith("pair_monitor")
        else _valid_date(meta.get("date")) or _date_from_tag(tag_id)
    )
    event_date = event_date or received.astimezone(ZoneInfo(timezone_name)).date().isoformat()

    if event_type.startswith("pair_monitor"):
        datetime_ist = payload.get("datetime_ist")
        if not isinstance(datetime_ist, str) or not datetime_ist.strip():
            raise WebhookValidationError("pair monitor payload requires datetime_ist")
        if _valid_date(payload.get("date")) is None:
            raise WebhookValidationError("pair monitor payload requires a valid date")
        if event_type == "pair_monitor_signal":
            required = ("strike", "ce_symbol", "pe_symbol", "ce_signal", "pe_signal", "pair")
            missing = [key for key in required if payload.get(key) in (None, "")]
            if missing:
                raise WebhookValidationError("valid pair monitor payload missing: " + ", ".join(missing))
            if payload.get("pair") not in {"CE_BUY+PE_SELL", "PE_BUY+CE_SELL"}:
                raise WebhookValidationError("pair monitor pair value is unsupported")
            if payload.get("ce_signal") not in {"BUY", "SELL"} or payload.get("pe_signal") not in {"BUY", "SELL"}:
                raise WebhookValidationError("pair monitor CE/PE signals must be BUY or SELL")
            expected_signals = (
                ("BUY", "SELL") if payload["pair"] == "CE_BUY+PE_SELL"
                else ("SELL", "BUY")
            )
            if (payload["ce_signal"], payload["pe_signal"]) != expected_signals:
                raise WebhookValidationError("pair monitor signals do not match pair value")
            try:
                strike = int(payload["strike"])
            except (TypeError, ValueError):
                raise WebhookValidationError("pair monitor strike must be an integer")
            if strike <= 0:
                raise WebhookValidationError("pair monitor strike must be positive")
            try:
                signal_dt = datetime.strptime(datetime_ist.replace(" IST", ""), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                raise WebhookValidationError("datetime_ist must use YYYY-MM-DD HH:MM:SS IST")
            pair_slug = "CE_BUY_PE_SELL" if payload["pair"] == "CE_BUY+PE_SELL" else "PE_BUY_CE_SELL"
            tag_id = f"{event_date.replace('-', '')}-{signal_dt.strftime('%H%M%S')}-{strike}-{pair_slug}"
            if not _TAG_RE.fullmatch(tag_id):
                raise WebhookValidationError("generated pair monitor tag_id is invalid")
        else:
            tag_id = None
        normalized = {
            "date": event_date,
            "datetime_ist": datetime_ist,
            "nifty_ltp": payload.get("nifty_ltp"),
            "strike": payload.get("strike"),
            "ce_symbol": payload.get("ce_symbol"),
            "pe_symbol": payload.get("pe_symbol"),
            "ce_signal": payload.get("ce_signal"),
            "pe_signal": payload.get("pe_signal"),
            "pair": payload.get("pair"),
            "ce_ltp": payload.get("ce_ltp"),
            "pe_ltp": payload.get("pe_ltp"),
            "confirmed_price": payload.get("confirmed_price"),
            "entry_price": payload.get("entry_price"),
            "calculated_target": _calculate_pair_monitor_target(payload.get("entry_price")),
            "entry_hit_ist": payload.get("entry_hit_ist"),
            "is_valid": str(payload.get("is_valid")).lower(),
        }
        indicator = str(payload.get("indicator") or "adv_supertrend_pair_monitor")
    elif event_type == "supertrend":
        if not isinstance(payload.get("signal_event"), str) or not payload.get("signal_event"):
            raise WebhookValidationError("supertrend payload requires signal_event")
        normalized = {
            "signal_event": payload["signal_event"],
            "is_shock": payload.get("is_shock"),
            "is_valid": payload.get("is_valid"),
            "meta": _json_safe(meta),
        }
        indicator = str(payload.get("indicator") or "adv_supertrend_pair_monitor")
    elif event_type == "xm_levels":
        if not isinstance(payload.get("signal_event"), str) or not payload.get("signal_event"):
            raise WebhookValidationError("XM levels payload requires signal_event")
        targets_raw = payload.get("TARGET_LEVELS")
        targets = targets_raw.split("_") if isinstance(targets_raw, str) else []
        if len(targets) != 3 or not all(part.strip() for part in targets):
            raise WebhookValidationError("TARGET_LEVELS must contain three underscore-separated values")
        stoploss = payload.get("STOPLOSS")
        if stoploss is None or str(stoploss).strip() == "":
            raise WebhookValidationError("XM levels payload requires STOPLOSS")
        normalized = {
            "signal_event": payload["signal_event"],
            "target_levels": targets,
            "stoploss": str(stoploss),
            "is_shock": payload.get("is_shock"),
            "is_valid": payload.get("is_valid"),
            "meta": _json_safe(meta),
        }
        indicator = str(payload.get("indicator") or "adv_supertrend_pair_monitor")
    else:
        if "eventid" not in payload or "target" not in payload:
            raise WebhookValidationError("exit payload requires eventid and target")
        normalized = {
            "signal_event": str(payload["eventid"]),
            "target": payload["target"],
            "exit": True,
        }
        indicator = str(payload.get("indicator") or "adv_supertrend_pair_monitor")

    # Fingerprint is stable across key ordering and is used to suppress retries.
    canonical = json.dumps(_json_safe(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {
        "event_id": fingerprint,
        "event_type": event_type,
        "indicator": indicator,
        "tag_id": tag_id,
        "date": event_date,
        "received_at": received_text,
        "storage_bucket": storage_bucket,
        "normalized": normalized,
        "payload": _json_safe(payload),
    }


class TradingViewWebhookService:
    def __init__(self, *, db=None, storage_dir: str | Path,
                 timezone_name: str = "Asia/Kolkata") -> None:
        self.db = db
        self.storage_dir = Path(storage_dir)
        self.timezone_name = timezone_name

    def _append_local(self, bucket: str, event: dict[str, Any]) -> bool:
        folder = self.storage_dir / "tradingview_webhooks"
        if bucket == "unprocessed":
            folder = folder / "unprocessed"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{event['date']}.json"
        with _FILE_LOCK:
            document = {
                "_id": event["date"],
                "date": event["date"],
                "timezone": self.timezone_name,
                "source": "tradingview",
            }
            document["signals" if bucket == "processed" else "events"] = (
                {} if bucket == "processed" else []
            )
            if path.exists():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        document = loaded
                except (OSError, json.JSONDecodeError):
                    raise WebhookStorageError(f"cannot read existing archive: {path}")

            if bucket == "processed":
                signals = document.setdefault("signals", {})
                signal = signals.setdefault(event["tag_id"], {
                    "tag_id": event["tag_id"],
                    "indicator": event["indicator"],
                    "events": [],
                })
                if any(item.get("event_id") == event["event_id"] for item in signal["events"]):
                    return False
                signal["events"].append(event)
            else:
                events = document.setdefault("events", [])
                if any(item.get("event_id") == event["event_id"] for item in events):
                    return False
                events.append(event)

            fd, temporary = tempfile.mkstemp(prefix=f".{event['date']}.", suffix=".tmp", dir=folder)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(document, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return True

    def _append_mongo(self, collection_name: str, event: dict[str, Any], bucket: str) -> bool:
        if self.db is None:
            raise WebhookStorageError("MongoDB is not configured")
        collection = self.db[collection_name]
        date = event["date"]
        initial_document = {
            "date": date,
            "timezone": self.timezone_name,
            "source": "tradingview",
            "signals": {},
            "events": [],
        }
        collection.update_one(
            {"_id": date},
            {"$setOnInsert": initial_document},
            upsert=True,
        )
        if bucket == "processed":
            # tag_id is restricted to safe characters before it is used as a field path.
            prefix = f"signals.{event['tag_id']}"
            collection.update_one(
                {"_id": date, f"{prefix}.event_ids": {"$ne": event["event_id"]}},
                {
                    "$set": {
                        f"{prefix}.tag_id": event["tag_id"],
                        f"{prefix}.indicator": event["indicator"],
                    },
                    "$push": {
                        f"{prefix}.events": event,
                        f"{prefix}.event_ids": event["event_id"],
                    },
                },
                upsert=False,
            )
            query = {"_id": date, f"{prefix}.event_ids": event["event_id"]}
        else:
            collection.update_one(
                {"_id": date, "events.event_id": {"$ne": event["event_id"]}},
                {"$push": {"events": event}},
                upsert=False,
            )
            query = {"_id": date, "events.event_id": event["event_id"]}
        return collection.find_one(query, {"_id": 1}) is not None

    def _persist(self, bucket: str, collection_name: str, event: dict[str, Any]) -> dict[str, Any]:
        local_added = self._append_local(bucket, event)
        try:
            mongo_added = self._append_mongo(collection_name, event, bucket)
        except Exception as exc:
            logger.exception("MongoDB persistence failed for TradingView event %s", event["event_id"])
            raise WebhookStorageError(str(exc)) from exc
        return {"local_saved": local_added, "mongo_saved": mongo_added}

    def ingest(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        try:
            event = normalize_payload(payload, timezone_name=self.timezone_name)
        except Exception as exc:
            raw = _json_safe(payload) if isinstance(payload, Mapping) else {"raw": str(payload)}
            received = datetime.now(timezone.utc)
            candidate_tag = raw.get("tag_id") or raw.get("tagid")
            event_date = _valid_date((raw.get("meta") or {}).get("date") if isinstance(raw.get("meta"), Mapping) else None)
            event_date = event_date or _date_from_tag(candidate_tag)
            event_date = event_date or received.astimezone(ZoneInfo(self.timezone_name)).date().isoformat()
            canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            failed = {
                "event_id": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
                "date": event_date,
                "received_at": received.isoformat(),
                "reason": f"{type(exc).__name__}: {exc}",
                "payload": raw,
            }
            try:
                persisted = self._persist("unprocessed", "webhook_unprocessed_events", failed)
            except WebhookStorageError:
                # Local archive is attempted before Mongo; propagate when Mongo fails
                # so the caller knows persistence was only partially successful.
                raise
            return {"status": "unprocessed", "reason": failed["reason"], **persisted}

        bucket = event.get("storage_bucket", "processed")
        persisted = self._persist(bucket, "webhook_events", event)
        return {
            "status": "processed",
            "event_type": event["event_type"],
            "tag_id": event["tag_id"],
            "date": event["date"],
            "event_id": event["event_id"],
            **persisted,
        }
