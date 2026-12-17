"""Thread-safe MongoDB client lifecycle."""
import threading
from typing import Optional
from pymongo import MongoClient
from pymongo.database import Database
from core.config import MONGO_DB_NAME, MONGO_URI
from core.logger import get_logger

logger = get_logger(__name__)
_client: Optional[MongoClient] = None
_db: Optional[Database] = None
_lock = threading.Lock()

def get_mongo_db() -> Database:
    global _client, _db
    if _db is not None:
        return _db
    with _lock:
        if _db is None:
            client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
            try:
                client.admin.command("ping")
                database = client[MONGO_DB_NAME]
            except Exception:
                client.close()
                logger.exception("MongoDB connection failed")
                raise
            _client, _db = client, database
            logger.info("Connected to MongoDB database %s", MONGO_DB_NAME)
    return _db

def close_mongo_client() -> None:
    global _client, _db
    with _lock:
        if _client is not None:
            _client.close()
        _client, _db = None, None
