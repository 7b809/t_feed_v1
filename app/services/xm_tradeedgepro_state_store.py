"""Atomic persistence for XM-TradeEdgePro runtime snapshots."""
from __future__ import annotations
import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from app.config import INDEX_METADATA, Settings

logger = logging.getLogger(__name__)

class XmTradeEdgeProStateStore:
    def __init__(self, config: Settings) -> None:
        self.base_dir = config.xm_tradeedgepro_state_path

    def ensure_index_directories(self) -> None:
        for meta in INDEX_METADATA.values():
            folder = str(meta.get("folder") or "index").strip().lower()
            (self.base_dir / "index" / folder).mkdir(parents=True, exist_ok=True)

    def state_file(self, instrument_key: str, meta: dict[str, Any]) -> Path:
        canonical = INDEX_METADATA.get(instrument_key)
        if canonical is None:
            wanted = instrument_key.casefold()
            canonical = next((value for key, value in INDEX_METADATA.items() if key.casefold() == wanted), None)
        if canonical is not None or (meta.get("strike_type") or "").upper() == "INDEX":
            index_meta = canonical or meta
            folder = str(index_meta.get("folder") or meta.get("folder") or "index").strip().lower()
            return self.base_dir / "index" / folder / "xm_tradeedgepro.json"
        underlying = re.sub(r"[^a-z0-9._-]+", "_", str(meta.get("underlying") or meta.get("trading_symbol") or "unknown").lower()).strip("._") or "unknown"
        digest = hashlib.sha256(instrument_key.encode("utf-8")).hexdigest()[:16]
        return self.base_dir / "instruments" / underlying / f"{digest}.json"

    def save(self, instrument_key: str, meta: dict[str, Any], runtime: dict[str, Any]) -> Path:
        path = self.state_file(instrument_key, meta)
        path.parent.mkdir(parents=True, exist_ok=True)
        today = str(runtime.get("today_ist_date") or "")
        today_signals = []
        for signal in runtime.get("signals") or []:
            timestamp = str(signal.get("timestamp_iso") or "")
            if timestamp[:10] == today:
                today_signals.append(signal)
        payload = {
            "indicator": "xm_tradeedgepro", "instrument_key": instrument_key,
            "trading_symbol": meta.get("trading_symbol"), "underlying": meta.get("underlying"),
            "strike_type": meta.get("strike_type"), "expiry": meta.get("expiry"),
            "today_ist_date": runtime.get("today_ist_date"),
            "updated_at": runtime.get("updated_at") or datetime.now(timezone.utc).isoformat(),
            "data_scope": "today_only", "signal_count": len(today_signals),
            "signals": today_signals, "state": runtime.get("state") or {},
        }
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
        logger.debug("XM-TradeEdgePro state persisted instrument=%s path=%s", instrument_key, path)
        return path
