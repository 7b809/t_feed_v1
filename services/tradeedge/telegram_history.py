"""Compact Telegram rendering for combined XM-TradeEdge Pro signal history."""

from __future__ import annotations

from typing import Any, Iterable, List

from services.tradeedge.engine import _format_alert


TELEGRAM_SAFE_MESSAGE_LENGTH = 3500


def format_signal_history_messages(
    signals: Iterable[dict[str, Any]],
    max_length: int = TELEGRAM_SAFE_MESSAGE_LENGTH,
) -> List[str]:
    """Format recent index and CE/PE entries into Telegram-safe HTML messages."""
    items = list(signals or [])
    if not items:
        return []

    header = (
        "<b>📊 XM-TRADEEDGE PRO · SIGNAL HISTORY</b>\n"
        f"<i>Latest {len(items)} confirmed 1m entry signal(s)</i>\n\n"
    )
    messages: List[str] = []
    current = header

    for event in items:
        card = _format_alert(event)
        separator = "\n\n────────────\n\n" if current != header else ""
        candidate = current + separator + card
        if len(candidate) > max_length and current != header:
            messages.append(current)
            current = header + card
        else:
            current = candidate

        if len(current) > max_length and current == header + card:
            messages.append(current)
            current = header

    if current != header:
        messages.append(current)
    return messages
