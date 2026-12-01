# services/touch_arbitration_service.py
"""Deterministic arbitration for simultaneous index and option-pivot touches."""

from __future__ import annotations

from typing import Optional

from core.config import STRATEGY_INDEX_PRIORITY
from core.logger import get_logger

logger = get_logger(__file__)


def arbitrate_touches(touches: list[dict]) -> Optional[dict]:
    """Return the highest-priority touch, annotated with metadata.

    The returned dict gains:
        priority                 : index in STRATEGY_INDEX_PRIORITY
        simultaneous_touches     : the remaining touches (diagnostic)
    """
    if not touches:
        return None

    priority_map = {k: i for i, k in enumerate(STRATEGY_INDEX_PRIORITY)}

    def _sort_key(touch: dict) -> tuple:
        # Both sources share the same underlying index priority. If an index
        # OR and its NIFTY option-pivot source trigger in the same scan/minute,
        # prefer the established index OR path. Remaining ties are stable and
        # deterministic by instrument key.
        source_rank = 0 if touch.get("source", "index_or") == "index_or" else 1
        return (
            priority_map.get(touch.get("index_key"), 999),
            source_rank,
            str(touch.get("trigger_instrument_key") or ""),
            str(touch.get("side") or ""),
        )

    sorted_touches = sorted(touches, key=_sort_key)
    winner = dict(sorted_touches[0])
    winner["priority"] = priority_map.get(winner["index_key"], 999)
    winner["simultaneous_touches"] = [
        {
            "index_key": t["index_key"],
            "side": t["side"],
            "trigger_level": t["trigger_level"],
            "trigger_value": t["trigger_value"],
            "priority": priority_map.get(t["index_key"], 999),
            "source": t.get("source", "index_or"),
            "trigger_instrument_key": t.get("trigger_instrument_key"),
            "trigger_trading_symbol": t.get("trigger_trading_symbol"),
        }
        for t in sorted_touches[1:]
    ]

    logger.info(
        "Arbitration: winner=%s/%s source=%s (priority=%d), simultaneous=%d",
        winner["index_key"], winner["side"], winner.get("source", "index_or"),
        winner["priority"], len(winner["simultaneous_touches"]),
    )
    return winner