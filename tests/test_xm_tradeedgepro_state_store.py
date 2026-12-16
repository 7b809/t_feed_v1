"""Daily persistence contract for XM-TradeEdgePro signal history."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from app.config import Settings
from app.services.xm_tradeedgepro_state_store import XmTradeEdgeProStateStore


def test_state_store_persists_only_signals_from_snapshot_trading_date(tmp_path: Path):
    config = Settings(xm_tradeedgepro_state_dir=tmp_path)
    store = XmTradeEdgeProStateStore(config)
    runtime = {
        "today_ist_date": "2026-12-16",
        "updated_at": "2026-12-16T15:30:00+05:30",
        "signals": [
            {"timestamp_iso": "2026-12-15T15:00:00+05:30", "trade_id": "OLD"},
            {"timestamp_iso": "2026-12-16T09:20:00+05:30", "trade_id": "TODAY"},
        ],
        "state": {"today_signal_count": 1},
    }
    path = store.save(
        "NSE_INDEX|Nifty 50",
        {"canonical": "NIFTY", "folder": "nifty", "strike_type": "INDEX"},
        runtime,
    )
    saved = json.loads(path.read_text(encoding="utf-8"))

    assert saved["data_scope"] == "today_only"
    assert saved["signal_count"] == 1
    assert [item["trade_id"] for item in saved["signals"]] == ["TODAY"]
