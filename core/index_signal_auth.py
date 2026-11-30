"""Header-only API-key authentication for external index signal endpoints."""
from __future__ import annotations
import hmac
from fastapi import Header, HTTPException
from core.config import INDEX_SIGNAL_API_KEY

async def require_index_signal_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    """Require INDEX_SIGNAL_API_KEY in the X-API-Key HTTP header."""
    expected = INDEX_SIGNAL_API_KEY
    if len(expected) < 32:
        raise HTTPException(status_code=503, detail="INDEX_SIGNAL_API_KEY is not configured with at least 32 characters.")
    if not isinstance(x_api_key, str) or len(x_api_key) != len(expected):
        raise HTTPException(status_code=401, detail="A valid X-API-Key header is required.")
    if not hmac.compare_digest(x_api_key.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid X-API-Key.")
