"""Shared registry-backed instrument search used by API routes and TradeEdge."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from services.instrument_registry import instrument_registry


def search_instrument_registry(query: str, limit: int = 15) -> dict[str, Any]:
    q = str(query or "").strip()
    limit = max(1, min(int(limit), 50))
    if not q:
        return {
            "query": query, "count": 0, "total_matches": 0,
            "results": [], "generated_at": datetime.now(timezone.utc).isoformat(),
        }
    q_lower, q_upper = q.lower(), q.upper()
    scored = []
    for entry in instrument_registry.all():
        symbol = str(entry.get("trading_symbol") or "")
        symbol_lower = symbol.lower()
        underlying = str(entry.get("underlying") or "").lower()
        strike = str(entry.get("strike_price") or "")
        strike_type = str(entry.get("strike_type") or "").upper()
        score = 0
        if q_lower in symbol_lower:
            score += 10
            if symbol_lower.startswith(q_lower):
                score += 5
        if q_lower in underlying:
            score += 3
        if strike and (q_lower == strike or strike.startswith(q_lower)):
            score += 4
        if strike_type and q_upper == strike_type:
            score += 2
        if score > 0:
            scored.append({
                "_score": score,
                "instrument_key": entry.get("instrument_key"),
                "trading_symbol": entry.get("trading_symbol"),
                "underlying": entry.get("underlying"),
                "strike": entry.get("strike_price"),
                "type": entry.get("strike_type"),
                "expiry": entry.get("expiry"),
                "is_index": bool(entry.get("is_index")),
            })
    scored.sort(key=lambda item: (
        -int(item.get("_score") or 0),
        str(item.get("trading_symbol") or ""),
    ))
    total = len(scored)
    results = scored[:limit]
    for item in results:
        item.pop("_score", None)
    return {
        "query": query,
        "count": len(results),
        "total_matches": total,
        "results": results,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
