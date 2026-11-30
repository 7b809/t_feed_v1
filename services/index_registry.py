"""Supported index identities and strike-normalization rules."""
from __future__ import annotations
from typing import Any
from urllib.parse import unquote

INDEX_REGISTRY: dict[str, dict[str, Any]] = {
    "NSE_INDEX|Nifty 50": {"underlying_symbol": "NIFTY", "exchange": "NSE", "segment": "NSE_INDEX", "strike_step": 50},
    "NSE_INDEX|Nifty Bank": {"underlying_symbol": "BANKNIFTY", "exchange": "NSE", "segment": "NSE_INDEX", "strike_step": 100},
    "NSE_INDEX|Nifty Fin Service": {"underlying_symbol": "FINNIFTY", "exchange": "NSE", "segment": "NSE_INDEX", "strike_step": 50},
    "NSE_INDEX|Nifty Mid Select": {"underlying_symbol": "MIDCPNIFTY", "exchange": "NSE", "segment": "NSE_INDEX", "strike_step": 25},
    "BSE_INDEX|SENSEX": {"underlying_symbol": "SENSEX", "exchange": "BSE", "segment": "BSE_INDEX", "strike_step": 100},
    "BSE_INDEX|BANKEX": {"underlying_symbol": "BANKEX", "exchange": "BSE", "segment": "BSE_INDEX", "strike_step": 100},
}
_ALIAS_TO_KEY = {
    "NIFTY": "NSE_INDEX|Nifty 50", "NIFTY 50": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank", "NIFTY BANK": "NSE_INDEX|Nifty Bank",
    "FINNIFTY": "NSE_INDEX|Nifty Fin Service", "NIFTY FIN SERVICE": "NSE_INDEX|Nifty Fin Service",
    "MIDCPNIFTY": "NSE_INDEX|Nifty Mid Select", "NIFTY MID SELECT": "NSE_INDEX|Nifty Mid Select",
    "SENSEX": "BSE_INDEX|SENSEX", "BANKEX": "BSE_INDEX|BANKEX",
}

def resolve_index(underlying_key: str | None) -> dict[str, Any]:
    raw = unquote(str(underlying_key or "NSE_INDEX|Nifty 50")).strip() or "NSE_INDEX|Nifty 50"
    canonical = raw if raw in INDEX_REGISTRY else _ALIAS_TO_KEY.get(raw.upper())
    if canonical is None:
        raise ValueError(f"Unsupported index '{raw}'. Supported values: {', '.join(sorted(_ALIAS_TO_KEY))}.")
    return {"underlying_key": canonical, **INDEX_REGISTRY[canonical]}
