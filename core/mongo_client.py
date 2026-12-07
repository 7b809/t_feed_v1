"""Thread-safe MongoDB client access for the watcher."""
from threading import Lock

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from config import settings
from core.logger import get_logger

logger = get_logger(__name__)
_CLIENT: MongoClient | None = None
_CLIENT_LOCK = Lock()


def get_mongo_client() -> MongoClient:
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT

    with _CLIENT_LOCK:
        if _CLIENT is not None:
            return _CLIENT
        if not settings.mongo_uri:
            raise RuntimeError("MONGO_URI is not configured in the environment")
        if not settings.mongo_database:
            raise RuntimeError("MONGO_DATABASE is not configured in the environment")

        try:
            client = MongoClient(
                settings.mongo_uri,
                serverSelectionTimeoutMS=settings.mongo_server_selection_timeout_ms,
                appname="opc-watcher",
            )
            client.admin.command("ping")
            _CLIENT = client
            logger.info("MongoDB connection established")
            return _CLIENT
        except PyMongoError as exc:
            logger.error("MongoDB connection failed (%s)", type(exc).__name__)
            raise RuntimeError("Unable to connect to MongoDB") from exc


def get_mongo_db():
    return get_mongo_client()[settings.mongo_database]


def close_mongo_client() -> None:
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is not None:
            _CLIENT.close()
            _CLIENT = None
            logger.info("MongoDB connection closed")
