"""Natural-language intent detection for native AlgoAI skill execution."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class OptionChainRequest:
    index: str
    expiry: str
    window: int


_INDEX_PATTERNS = (
    ("BANKNIFTY", r"\b(?:BANK\s*NIFTY|BANKNIFTY|NIFTY\s+BANK)\b"),
    ("MIDCPNIFTY", r"\b(?:MIDCPNIFTY|MID\s*CAP\s*NIFTY|NIFTY\s+MID\s+SELECT)\b"),
    ("SENSEX", r"\bSENSEX\b"),
    ("NIFTY", r"\bNIFTY\b"),
)
_EXPIRY_ALIASES = (
    "current_week",
    "next_week",
    "far_week",
    "current_month",
    "next_month",
    "far_month",
    "nearest",
)


def detect_option_chain_request(prompt: str) -> OptionChainRequest | None:
    """Recognize an option-chain analysis request and extract safe CLI inputs.

    Missing values intentionally follow the existing script defaults:
    NIFTY, nearest expiry, and a 12-strike interval window.
    """
    text = " ".join((prompt or "").strip().split())
    lowered = text.casefold()
    option_chain_intent = (
        ("option" in lowered and "chain" in lowered)
        or "option-chain" in lowered
        or "optionchain" in lowered
        or ("pcr" in lowered and ("oi" in lowered or "open interest" in lowered))
    )
    if not option_chain_intent:
        return None

    index = "NIFTY"
    for candidate, pattern in _INDEX_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            index = candidate
            break

    expiry = "nearest"
    date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if date_match:
        expiry = date_match.group(1)
    else:
        normalized = re.sub(r"[\s-]+", "_", lowered)
        for alias in _EXPIRY_ALIASES:
            # Underscores are separators in normalized user text, but Python's
            # word-boundary token (\\b) treats underscores as word characters.
            # Alphanumeric lookarounds correctly match full aliases between them.
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", normalized):
                expiry = alias
                break

    window = 12
    window_match = re.search(
        r"\b(?:window|strike\s+window|strikes?)\s*(?:of|is|=|:)?\s*(\d+)\b",
        lowered,
    )
    if window_match:
        window = int(window_match.group(1))
    if not 1 <= window <= 50:
        raise ValueError("Option-chain window must be between 1 and 50.")

    return OptionChainRequest(index=index, expiry=expiry, window=window)
