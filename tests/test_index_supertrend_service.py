from services import index_supertrend_service as service


def test_orchestrator_returns_ce_and_pe_signals_with_contract_metadata(monkeypatch):
    monkeypatch.setattr(service, "get_index_spot_quote", lambda key: {
        "status": "SUCCESS", "underlying_key": key, "underlying_symbol": "NIFTY",
        "last_price": 25607.2, "quote_timestamp": "2026-11-30T10:00:00+05:30",
    })
    contracts = [
        {"instrument_key": "NSE_FO|CE123", "instrument_type": "CE", "trading_symbol": "NIFTY 25600 CE",
         "exchange": "NSE", "segment": "NSE_FO", "expiry": "2026-12-01", "strike_price": 25600,
         "lot_size": 65, "tick_size": 0.05, "freeze_quantity": 1800, "minimum_lot": 1, "weekly": True,
         "market_data": {"ltp": 125.0}},
        {"instrument_key": "NSE_FO|PE123", "instrument_type": "PE", "trading_symbol": "NIFTY 25600 PE",
         "exchange": "NSE", "segment": "NSE_FO", "expiry": "2026-12-01", "strike_price": 25600,
         "lot_size": 65, "tick_size": 0.05, "freeze_quantity": 1800, "minimum_lot": 1, "weekly": True,
         "market_data": {"ltp": 130.0}},
    ]
    monkeypatch.setattr(service, "get_nearest_expiry_option_contracts", lambda **kwargs: {
        "status": "SUCCESS", "expiry_used": "2026-12-01",
        "ce_contracts": [contracts[0]], "pe_contracts": [contracts[1]],
    })
    monkeypatch.setattr(service, "get_history_api", lambda: object())
    candle_calls = []

    def fake_candles(instrument_key, **kwargs):
        candle_calls.append(instrument_key)
        return {"confirmed_candles": [{"instrument_key": instrument_key, "close": 100}]}

    monkeypatch.setattr(service, "fetch_merged_one_minute_candles", fake_candles)
    monkeypatch.setattr(service, "get_confirmed_supertrend_signals", lambda candles, **kwargs: [{
        "signal_type": "BULLISH" if candles[0]["instrument_key"].endswith("CE123") else "BEARISH",
        "price": candles[0]["close"], "time": "2026-11-30T10:00:00+05:30",
    }])
    result = service.get_index_ce_pe_supertrend("NIFTY", include_signal_history=True)
    assert result["underlying"]["normalized_strike"] == 25600
    assert result["expiry_used"] == "2026-12-01"
    assert set(result["contracts"]) == {"CE", "PE"}
    assert result["contracts"]["CE"]["contract"]["instrument_key"] == "NSE_FO|CE123"
    assert result["contracts"]["CE"]["contract"]["trading_symbol"] == "NIFTY 25600 CE"
    assert result["contracts"]["CE"]["last_signal"]["signal_type"] == "BULLISH"
    assert result["contracts"]["PE"]["last_signal"]["signal_type"] == "BEARISH"
    assert result["underlying"]["last_signal"]["signal_type"] == "BEARISH"
    assert result["underlying"]["supertrend_status"] == "SUCCESS"
    assert len(result["underlying"]["signal_history"]) == 1
    assert len(result["contracts"]["CE"]["signal_history"]) == 1
    assert len(result["contracts"]["PE"]["signal_history"]) == 1
    assert candle_calls == ["NSE_INDEX|Nifty 50", "NSE_FO|CE123", "NSE_FO|PE123"]
