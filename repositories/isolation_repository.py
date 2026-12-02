# repositories/isolation_repository.py
"""MongoDB persistence for the isolation document.

Primary doc:   project_info._id = "instrument_isolation"   (single, overwritten)
Audit history: isolation_events.*                          (one per isolation)
"""

from __future__ import annotations

from typing import Optional

from core.config import (
    PROJECT_INFO_COLLECTION,
    ISOLATION_DOC_ID,
    ISOLATION_EVENTS_COLLECTION,
)
from core.logger import get_logger
from core.mongo_client import get_mongo_db

logger = get_logger(__file__)


class IsolationRepository:
    def __init__(self):
        self.db = get_mongo_db()

    # ------------------------------------------------------------------ #
    def get_current(self) -> Optional[dict]:
        """Return the canonical current-isolation singleton, if present."""
        return self.db[PROJECT_INFO_COLLECTION].find_one({"_id": ISOLATION_DOC_ID})

    def get_latest_history_for_date(self, trade_date: str) -> Optional[dict]:
        """Return the latest isolation event for a trade date.

        History event IDs are event-specific (date + trigger + selected
        instrument). They must not be confused with the current singleton ID.
        """
        return self.db[ISOLATION_EVENTS_COLLECTION].find_one(
            {"trade_date_ist": trade_date},
            sort=[("isolation_created_at", -1)],
        )

    def get_restoration_record(self, trade_date: str) -> Optional[dict]:
        """Resolve today's canonical active record for startup restoration.

        The history event is preferred because it is the durable event snapshot
        and can contain a correction made after the current singleton/archive
        was written. The singleton is the fallback when no event exists.
        """
        history = self.get_latest_history_for_date(trade_date)
        current = self.get_current()
        current_today = (
            current if current and current.get("trade_date_ist") == trade_date
            and current.get("status", "ACTIVE") == "ACTIVE" else None
        )
        history_active = (
            history if history and history.get("status", "ACTIVE") == "ACTIVE"
            else None
        )

        if history_active:
            if current_today and (
                current_today.get("instrument_key") != history_active.get("instrument_key")
                or (current_today.get("opposite_leg") or {}).get("instrument_key")
                != (history_active.get("opposite_leg") or {}).get("instrument_key")
            ):
                logger.warning(
                    "Isolation state mismatch for %s: current singleton primary=%s "
                    "opposite=%s; latest history primary=%s opposite=%s. "
                    "Using latest history event for restoration.",
                    trade_date,
                    current_today.get("instrument_key"),
                    (current_today.get("opposite_leg") or {}).get("instrument_key"),
                    history_active.get("instrument_key"),
                    (history_active.get("opposite_leg") or {}).get("instrument_key"),
                )
            return history_active

        return current_today

    def upsert_current(self, record: dict) -> None:
        """Replace the canonical singleton regardless of the source document _id."""
        current = dict(record)
        current["_id"] = ISOLATION_DOC_ID
        self.db[PROJECT_INFO_COLLECTION].replace_one(
            {"_id": ISOLATION_DOC_ID}, current, upsert=True
        )

    def append_history(self, record: dict) -> None:
        history = dict(record)
        history.pop("_id", None)
        history["_id"] = (
            f"{record['trade_date_ist']}__{record['trigger_index']}__"
            f"{record['trigger_side']}__"
            f"{record['instrument_key'].replace('|', '_')}"
        )
        try:
            self.db[ISOLATION_EVENTS_COLLECTION].replace_one(
                {"_id": history["_id"]}, history, upsert=True
            )
        except Exception:
            logger.exception("History write failed (non-fatal)")

    def list_history(self, limit: int = 20) -> list[dict]:
        cursor = (
            self.db[ISOLATION_EVENTS_COLLECTION]
            .find({})
            .sort("trade_date_ist", -1)
            .limit(limit)
        )
        return list(cursor)