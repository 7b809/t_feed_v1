from services.tradeedge.option_selector import (
    OptionSelectionError, normalize_to_nearest_strike, resolve_option_pair,
)


def test_nearest_50_strike_examples():
    assert normalize_to_nearest_strike(25437) == 25450
    assert normalize_to_nearest_strike(25478) == 25500


def test_halfway_rounds_up_deterministically():
    assert normalize_to_nearest_strike(25425) == 25450


def test_option_pair_uses_first_search_result_and_same_expiry():
    calls = []

    def search(query, limit=15):
        calls.append((query, limit))
        side = query.split()[-1]
        return {"results": [{
            "instrument_key": f"NSE_FO|{side}",
            "trading_symbol": f"NIFTY 25450 {side} 31-DEC-2026",
            "underlying": "NIFTY",
            "strike": 25450,
            "type": side,
            "expiry": "2026-12-31",
        }]}

    pair = resolve_option_pair(25437, search)
    assert pair["strike"] == 25450
    assert pair["ce"]["instrument_key"] == "NSE_FO|CE"
    assert pair["pe"]["instrument_key"] == "NSE_FO|PE"
    assert pair["expiry"] == "2026-12-31"
    assert calls == [("NIFTY 25450 CE", 50), ("NIFTY 25450 PE", 50)]


def test_option_pair_rejects_mismatched_expiries():
    def search(query, limit=15):
        side = query.split()[-1]
        return {"results": [{
            "instrument_key": f"NSE_FO|{side}",
            "trading_symbol": f"NIFTY 25450 {side}",
            "underlying": "NIFTY",
            "strike": 25450,
            "type": side,
            "expiry": "2026-12-31" if side == "CE" else "2027-01-07",
        }]}

    try:
        resolve_option_pair(25437, search)
    except OptionSelectionError as exc:
        assert "different expiries" in str(exc)
    else:
        raise AssertionError("Expected mismatched CE/PE expiries to be rejected")


def test_option_pair_rejects_empty_search_result():
    def search(query, limit=15):
        return {"results": []}

    try:
        resolve_option_pair(25437, search)
    except OptionSelectionError as exc:
        assert "No registered" in str(exc)
    else:
        raise AssertionError("Expected missing contract to be rejected")


def test_lifecycle_trade_ids_are_instrument_specific():
    from services.tradeedge.strategy import TradeLifecycle

    stamp = "2026-12-14T09:16:00+05:30"
    bar = {"timestamp": stamp, "close": 100, "high": 100, "low": 100, "atr14": 2}
    signal = {"timestamp": stamp, "price": 100, "side": "LONG", "signal": "BUY"}
    index_trade = TradeLifecycle(instrument_tag="NIFTY_50").on_bar(bar, signal)[0]
    option_trade = TradeLifecycle(instrument_tag="NIFTY_25450_CE").on_bar(bar, signal)[0]
    assert index_trade["trade_id"] != option_trade["trade_id"]
    assert option_trade["trade_id"].startswith("NIFTY_25450_CE_")
