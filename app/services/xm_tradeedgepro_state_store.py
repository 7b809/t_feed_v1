"""Atomic per-instrument persistence for XM-TradeEdgePro."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import Settings

logger = logging.getLogger(__name__)
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class XmTradeEdgeProStateStore:
    def __init__(self, config: Settings) -> None:
        self.config = config
        self.state_dir = config.destination_dir / "_xm_tradeedgepro"

    @staticmethod
    def _safe(instrument_key: str) -> str:
        return _SAFE.sub("_", instrument_key)

    def state_file(self, instrument_key: str) -> Path:
        return self.state_dir / f"{self._safe(instrument_key)}.json"

    def load(self, instrument_key: str) -> dict[str, Any] | None:
        path = self.state_file(instrument_key)
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else None
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read XM-TradeEdgePro state %s: %s", path, exc)
            return None

    def save(
        self, instrument_key: str, meta: dict[str, Any],
        signals: list[dict[str, Any]], state: dict[str, Any], today_ist_date: str,
    ) -> Path:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_file(instrument_key)
        payload = {
            "indicator": "xm_tradeedgepro",
            "instrument": instrument_key,
            "contract": (
                "INDEX" if (meta.get("strike_type") or "").upper() == "INDEX"
                else meta.get("underlying") or meta.get("trading_symbol")
            ),
            "expiry": meta.get("expiry"),
            "trading_symbol": meta.get("trading_symbol"),
            "today_ist_date": today_ist_date,
            "data_scope": "today_only",
            "signal_count": len(signals),
            "signals": signals,
            "state": state,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False),
            encoding="utf-8",
        )
        temporary.replace(path)
        return path
