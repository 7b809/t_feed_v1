import pytest

from services.index_strike_service import normalize_index_strike


def test_nifty_spot_normalizes_to_nearest_50():
    result = normalize_index_strike("NIFTY", 25607.2)
    assert result["normalized_strike"] == 25600
    assert result["strike_step"] == 50


def test_nifty_half_step_rounds_up():
    result = normalize_index_strike("NSE_INDEX|Nifty 50", 25625)
    assert result["normalized_strike"] == 25650


def test_sensex_normalizes_to_nearest_100():
    result = normalize_index_strike("SENSEX", 84752.3)
    assert result["normalized_strike"] == 84800
    assert result["strike_step"] == 100


def test_midcpnifty_uses_25_point_step():
    result = normalize_index_strike("MIDCPNIFTY", 12712.1)
    assert result["normalized_strike"] == 12700
    assert result["strike_step"] == 25


def test_unknown_index_is_rejected():
    with pytest.raises(ValueError):
        normalize_index_strike("UNKNOWN", 100)
