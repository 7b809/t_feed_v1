"""Configuration for live index and option-chain archiving.

NIFTY is mandatory and cannot be disabled. Other underlyings are opt-in.
Market-window aliases are derived from the canonical environment settings.
"""
from core import config
INDEX_ARCHIVE_CONFIG = {
    "nifty": {
        "enabled": True,
        "instrument_key": "NSE_INDEX|Nifty 50",
        "label": "NIFTY 50",
        "strike_range_points": 1000,
        "mandatory": True,
    },
    "bank_nifty": {
        "enabled": False,
        "instrument_key": "NSE_INDEX|Nifty Bank",
        "label": "BANK NIFTY",
        "strike_range_points": 1500,
        "mandatory": False,
    },
    "sensex": {
        "enabled": False,
        "instrument_key": "BSE_INDEX|SENSEX",
        "label": "SENSEX",
        "strike_range_points": 1500,
        "mandatory": False,
    },
    "india_vix": {
        "enabled": False,
        "instrument_key": "NSE_INDEX|India VIX",
        "label": "INDIA VIX",
        "strike_range_points": 0,
        "mandatory": False,
        "option_chain_enabled": False,
    },
}
# Compatibility aliases for services that still import the legacy names.
def _parse_time(value, fallback):
    try:
        hour_text, minute_text = str(value).strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute
    except (TypeError, ValueError):
        pass
    return fallback

MARKET_FEED_START_HOUR, MARKET_FEED_START_MINUTE = _parse_time(
    config.MARKET_SESSION_START, (9, 0)
)
MARKET_FEED_STOP_HOUR, MARKET_FEED_STOP_MINUTE = _parse_time(
    config.MARKET_SESSION_END, (15, 45)
)

# Select options as soon as the underlying feed starts. If its first LTP
# has not arrived, the archive manager retries using OPTION_CHAIN_RETRY_SECONDS.
OPTION_CHAIN_SELECTION_HOUR = MARKET_FEED_START_HOUR
OPTION_CHAIN_SELECTION_MINUTE = MARKET_FEED_START_MINUTE
OPTION_CHAIN_RETRY_SECONDS = 60
ARCHIVE_FLUSH_SECONDS = 5
ARCHIVE_DATA_ROOT = "data/live_feed"
