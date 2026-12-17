"""Regression tests for Pine-v5 Supertrend and stop-loss parity."""
import math
import pytest
from app.services.supertrend_calculator import _build_reference_calculation, calculate_stoploss, calculate_supertrend


def candles():
    return [
        {"timestamp":"2026-12-11T09:15:00+05:30","open":100.0,"high":101.0,"low":99.0,"close":100.0},
        {"timestamp":"2026-12-11T09:16:00+05:30","open":91.0,"high":91.0,"low":89.0,"close":90.0},
        {"timestamp":"2026-12-11T09:17:00+05:30","open":119.0,"high":121.0,"low":119.0,"close":120.0},
    ]


@pytest.mark.parametrize(("signal","mode","line","expected"),[
    ("buy","ATR",70.0,85.0),("sell","ATR",130.0,115.0),
    ("buy","Percent",70.0,99.0),("sell","Percent",130.0,101.0),
    ("buy","Fixed Ticks",70.0,97.5),("sell","Fixed Ticks",130.0,102.5),
    ("buy","Supertrend Line",70.0,70.0),("sell","Supertrend Line",130.0,130.0),
])
def test_stoploss_modes_match_pine(signal,mode,line,expected):
    result=calculate_stoploss(signal,100.0,10.0,line,mode=mode,percent=1.0,fixed_ticks=50,tick_size=0.05)
    assert result["stoploss"] == expected
    assert result["stoploss_mode"] == mode
    assert result["stoploss_calculation"]["distance"] >= 0


def test_selected_source_is_used_for_band_values():
    row=[{"timestamp":"2026-12-11T09:15:00+05:30","open":105.0,"high":110.0,"low":90.0,"close":110.0}]
    _,hl2=calculate_supertrend(row,period=1,multiplier=1.0,source="hl2")
    _,close=calculate_supertrend(row,period=1,multiplier=1.0,source="close")
    assert hl2["supertrend"] == 80.0
    assert close["supertrend"] == 90.0


def test_buy_sell_signals_have_stoploss_and_reference_fields():
    signals,_=calculate_supertrend(candles(),period=1,multiplier=0.1,source="close")
    assert [s["signal"] for s in signals] == ["sell","buy"]
    for signal in signals:
        assert signal["stoploss"] is not None
        assert signal["stoploss_mode"] == "ATR"
        assert signal["entry_price"] == signal["confirmed_time_price"]
        assert signal["supertrend_line"] == signal["price"]
        assert signal["atr_at_signal"] > 0
        if signal["signal"] == "buy":
            assert signal["stoploss"] < signal["entry_price"]
        else:
            assert signal["stoploss"] > signal["entry_price"]


def test_default_source_matches_hl2():
    assert calculate_supertrend(candles(),period=1,multiplier=0.1) == calculate_supertrend(candles(),period=1,multiplier=0.1,source="hl2")


@pytest.mark.parametrize(("signal","entry","trigger","target","factor"),[
    ("buy",179.123456789,137.579312345,"sell_at",1.618),
    ("sell",179.123456789,185.501234567,"enter_at",0.618),
])
def test_reference_formula(signal,entry,trigger,target,factor):
    result=_build_reference_calculation(signal,entry,trigger)
    assert result["target"] == target
    assert result["inputs"]["signal_price"] == entry
    assert result["inputs"]["trigger_price"] == trigger
    assert result["inputs"]["multiplier"] == factor
    assert result["result"] == round(entry-factor*(trigger-entry),4)
    assert round(eval(result["expression"],{"__builtins__":{}},{}),4) == result["result"]


@pytest.mark.parametrize("entry,trigger",[(math.nan,10.0),(10.0,math.inf)])
def test_reference_rejects_non_finite(entry,trigger):
    with pytest.raises(ValueError,match="not finite"):
        _build_reference_calculation("buy",entry,trigger)
