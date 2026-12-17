"""Daily, date-keyed isolation audit document."""
from datetime import datetime
from core.config import ISOLATION_EVENTS_COLLECTION
from core.mongo_client import get_mongo_db

def _collection():
    return get_mongo_db()[ISOLATION_EVENTS_COLLECTION]

def record_event(trading_date: str, event_name: str, timestamp: datetime, details: dict | None = None) -> None:
    _collection().update_one(
        {"_id": trading_date},
        {
            "$setOnInsert": {"trading_date": trading_date, "created_at": timestamp},
            "$set": {"updated_at": timestamp},
            "$push": {"events": {"event": event_name, "timestamp": timestamp, "details": details or {}}},
        },
        upsert=True,
    )

def update_daily(trading_date: str, fields: dict, timestamp: datetime) -> None:
    _collection().update_one(
        {"_id": trading_date},
        {
            "$setOnInsert": {"trading_date": trading_date, "created_at": timestamp, "events": []},
            "$set": {**fields, "updated_at": timestamp},
        },
        upsert=True,
    )

def get_daily(trading_date: str) -> dict | None:
    return _collection().find_one({"_id": trading_date})
