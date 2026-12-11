"""Pytest coverage for Pine-compatible Supertrend reference-price metadata."""

import math

import pytest

from app.services.supertrend_calculator import (
    _build_reference_calculation,
    calculate_supertrend,
)


@pytest.mark.parametrize(
    ("signal", "signal_price", "trigger_price", "target", "multiplier", "formula"),
    [
        (
            "buy", 179.123456789, 137.579312345, "sell_at", 1.618,
            "signal_price - 1.618 * (trigger_price - signal_price)",
        ),
        (
            "sell", 179.123456789, 185.501234567, "enter_at", 0.618,
            "signal_price - 0.618 * (trigger_price - signal_price)",
        ),
    ],
)
def test_reference_calculation_contains_exact_inputs_and_expression(
    signal, signal_price, trigger_price, target, multiplier, formula
):
    calculation = _build_reference_calculation(signal, signal_price, trigger_price)

    expected_result = round(
        signal_price - multiplier * (trigger_price - signal_price), 4
    )
    expected_expression = (
        f"{repr(signal_price)} - {repr(multiplier)} * "
        f"({repr(trigger_price)} - {repr(signal_price)})"
    )

    assert calculation["target"] == target
    assert calculation["formula"] == formula
    assert calculation["inputs"] == {
        "signal_price": signal_price,
        "trigger_price": trigger_price,
        "multiplier": multiplier,
    }
    assert calculation["expression"] == expected_expression
    assert calculation["result"] == expected_result
    assert calculation["result"] == round(calculation["result"], 4)


def test_buy_and_sell_signals_include_backward_compatible_fields_and_metadata():
    # A small deterministic series that produces a SELL flip followed by BUY.
    candles = [
        {
            "timestamp": "2026-12-11T09:15:00+05:30",
            "high": 101.0,
            "low": 99.0,
            "close": 99.0,
        },
        {
            "timestamp": "2026-12-11T09:16:00+05:30",
            "high": 121.0,
            "low": 119.0,
            "close": 120.0,
        },
    ]

    signals, _ = calculate_supertrend(
        candles, period=1, multiplier=0.1, change_atr=True
    )

    assert [item["signal"] for item in signals] == ["sell", "buy"]

    for signal in signals:
        metadata = signal["reference_calculation"]
        target = "enter_at" if signal["signal"] == "sell" else "sell_at"

        assert target in signal
        assert metadata["target"] == target
        assert metadata["result"] == signal[target]
        assert signal["confirmed_time"] is not None
        assert signal["price"] == round(metadata["inputs"]["trigger_price"], 4)
        assert signal["confirmed_time_price"] == round(
            metadata["inputs"]["signal_price"], 4
        )

        # Independently recompute from the exact recorded inputs.
        inputs = metadata["inputs"]
        expected = round(
            inputs["signal_price"]
            - inputs["multiplier"] * (
                inputs["trigger_price"] - inputs["signal_price"]
            ),
            4,
        )
        assert expected == signal[target]


@pytest.mark.parametrize("signal_price,trigger_price", [(math.nan, 10.0), (10.0, math.inf)])
def test_reference_calculation_rejects_non_finite_inputs(signal_price, trigger_price):
    with pytest.raises(ValueError, match="not finite"):
        _build_reference_calculation("buy", signal_price, trigger_price)


def test_unknown_signal_does_not_create_reference_target():
    assert _build_reference_calculation("hold", 100.0, 99.0) is None
