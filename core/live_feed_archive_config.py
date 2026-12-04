"""Static configuration for live index and option-chain archiving.

NIFTY is mandatory and cannot be disabled. Other underlyings are opt-in.
This file is intentionally independent of .env.
"""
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
# Market-data WebSocket session window (Asia/Kolkata).
# Start at 09:16 and stop at 15:40; the end time is exclusive.
MARKET_FEED_START_HOUR = 9
MARKET_FEED_START_MINUTE = 16
MARKET_FEED_STOP_HOUR = 15
MARKET_FEED_STOP_MINUTE = 40

OPTION_CHAIN_SELECTION_HOUR = 9
OPTION_CHAIN_SELECTION_MINUTE = 16
OPTION_CHAIN_RETRY_SECONDS = 60
ARCHIVE_FLUSH_SECONDS = 5
ARCHIVE_DATA_ROOT = "data/live_feed"
