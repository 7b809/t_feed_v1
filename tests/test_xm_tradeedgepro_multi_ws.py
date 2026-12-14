"""Validation tests for the XM-TradeEdgePro multi-instrument WebSocket protocol."""
import pytest

from app.api.xm_tradeedgepro import normalize_instruments


def test_normalize_instruments_keeps_direct_keys_and_deduplicates():
    result = normalize_instruments(
        [
            {"instrument_key": "NSE_FO|52800", "trading_symbol": "NIFTY 25750 CE"},
            {"instrument_key": "NSE_FO|52801", "trading_symbol": "NIFTY 25750 PE"},
            {"instrument_key": "NSE_FO|52800", "trading_symbol": "duplicate"},
        ],
        maximum=2,
    )

    assert result == [
        {"instrument_key": "NSE_FO|52800", "trading_symbol": "NIFTY 25750 CE"},
        {"instrument_key": "NSE_FO|52801", "trading_symbol": "NIFTY 25750 PE"},
    ]


def test_normalize_instruments_rejects_invalid_key():
    with pytest.raises(ValueError, match="instrument_key is invalid"):
        normalize_instruments([{"instrument_key": "52800"}], maximum=10)


def test_normalize_instruments_enforces_unique_connection_limit():
    with pytest.raises(ValueError, match="2 unique instruments"):
        normalize_instruments(
            [
                {"instrument_key": "NSE_FO|52800"},
                {"instrument_key": "NSE_FO|52801"},
                {"instrument_key": "NSE_FO|52802"},
            ],
            maximum=2,
        )


def test_normalize_instruments_requires_non_empty_array():
    with pytest.raises(ValueError, match="non-empty array"):
        normalize_instruments([], maximum=10)
