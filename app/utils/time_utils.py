"""Shared timestamp parsing utilities used by the remaining services."""
from __future__ import annotations

from datetime import datetime
from typing import Any


def parse_ts(value: Any) -> datetime | None:
    """Parse an ISO timestamp or datetime; return None for unsupported values."""
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
