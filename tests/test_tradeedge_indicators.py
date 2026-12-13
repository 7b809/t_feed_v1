from services.tradeedge.indicator_calculator import atr, calculate_series, custom_supertrend, ema, hma, rsi


def make_bars(values):
    return [{"timestamp": "2026-12-01T09:15:00+05:30", "open": v,
             "high": v + 1, "low": v - 1, "close": v, "volume": 100}
            for v in values]


def test_pine_ema_recurrence_starts_at_first_value():
    assert ema([1, 2, 3, 4], 3) == [1, 1.5, 2.25, 3.125]


def test_wilder_atr_and_rsi_warmup():
    bars = make_bars(list(range(100, 130)))
    assert atr(bars, 14)[12] is None
    assert atr(bars, 14)[13] is not None
    assert rsi([float(x) for x in range(30)], 14)[14] == 100


def test_hma_warmup_and_supertrend_values():
    bars = make_bars([100 + i * 0.2 for i in range(60)])
    assert hma([float(i) for i in range(100)], 10)[-1] is not None
    st = custom_supertrend(bars, 5, 10)
    assert st[8] is None and st[-1] is not None


def test_indicator_series_exposes_pine_fields():
    bars = make_bars([24000 + i * 0.25 + (i % 7) * 0.1 for i in range(800)])
    out = calculate_series(bars)
    for key in ("rsi", "ema150", "ema250", "ema200", "hma55", "macd_hist",
                "adx", "atr14", "supertrend", "trend_state"):
        assert out[-1][key] is not None
