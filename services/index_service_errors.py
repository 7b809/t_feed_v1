"""Typed errors shared by standalone index services and API routes."""
from __future__ import annotations
from typing import Any

class IndexSignalServiceError(RuntimeError):
    """Expected failure while resolving index quotes, contracts, candles or signals."""
    def __init__(self, message: str, *, status_code: int = 502, step: str = "INDEX_SIGNAL", details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.step = step
        self.details = details or {}
