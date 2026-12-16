"""Optional MongoDB connection used by Pivot Levels project-info persistence."""
from __future__ import annotations

from pymongo import MongoClient
from app.config import Settings


class MongoDocumentService:
    """Owns the shared MongoDB client; instrument data is never read here."""

    def __init__(self, config: Settings):
        if not config.mongo_url:
            raise ValueError("MONGO_URL is required when MongoDB persistence is enabled")
        self.config = config
        self.client = MongoClient(
            config.mongo_url,
            serverSelectionTimeoutMS=config.mongo_timeout_ms,
            connectTimeoutMS=config.mongo_timeout_ms,
            socketTimeoutMS=config.mongo_timeout_ms,
        )

    def ping(self) -> bool:
        self.client.admin.command("ping")
        return True

    def close(self) -> None:
        self.client.close()
