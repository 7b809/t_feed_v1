from services.strike_service import calculate_target_strike, select_option_instruments

def test_rounding_to_next_50_increment():
    assert calculate_target_strike(25649.00) == 25650
    assert calculate_target_strike(25650.00) == 25650
    assert calculate_target_strike(25660.25) == 25700
    assert calculate_target_strike(25700.00) == 25700
    assert calculate_target_strike(25701.00) == 25750

def test_exact_pair_is_selected():
    instruments = [
        {"instrument_key": "CE25700", "trading_symbol": "NIFTY 25700 CE 22 DEC 26"},
        {"instrument_key": "PE25700", "trading_symbol": "NIFTY 25700 PE 22 DEC 26"},
        {"instrument_key": "CE25650", "trading_symbol": "NIFTY 25650 CE 22 DEC 26"},
        {"instrument_key": "PE25650", "trading_symbol": "NIFTY 25650 PE 22 DEC 26"},
    ]
    result = select_option_instruments(instruments, 25700)
    assert result["isolated_strike"] == 25700
    assert set(result["instruments"]) == {"CE", "PE"}
    assert result["selection_type"] == "exact"

def test_nearest_pair_and_higher_strike_tie_break():
    instruments = [
        {"instrument_key": "CE25650", "trading_symbol": "NIFTY 25650 CE 22 DEC 26"},
        {"instrument_key": "PE25650", "trading_symbol": "NIFTY 25650 PE 22 DEC 26"},
        {"instrument_key": "CE25750", "trading_symbol": "NIFTY 25750 CE 22 DEC 26"},
        {"instrument_key": "PE25750", "trading_symbol": "NIFTY 25750 PE 22 DEC 26"},
    ]
    result = select_option_instruments(instruments, 25700)
    assert result["isolated_strike"] == 25750
    assert result["selection_type"] == "nearest_pair"

def test_single_leg_fallback_keeps_one_leg_without_mixing_strikes():
    instruments = [
        {"instrument_key": "CE25650", "trading_symbol": "NIFTY 25650 CE 22 DEC 26"},
        {"instrument_key": "PE25750", "trading_symbol": "NIFTY 25750 PE 22 DEC 26"},
    ]
    result = select_option_instruments(instruments, 25700)
    assert result["isolated_strike"] == 25750
    assert set(result["instruments"]) == {"PE"}
    assert result["selection_type"] == "nearest_available_leg"
