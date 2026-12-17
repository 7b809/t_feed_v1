from types import SimpleNamespace

import pytest

from services import fetch_ohlc as service


def test_fetch_nifty_ohlc_normalizes_quote_and_closes_client(monkeypatch):
    calls = {}
    class ApiClient:
        def __init__(self, config): calls["token"] = config.access_token
        def close(self): calls["closed"] = True
    class QuoteApi:
        def __init__(self, client): pass
        def get_market_quote_ohlc(self, interval, instrument_key):
            calls["request"] = (interval, instrument_key)
            return SimpleNamespace(to_dict=lambda: {"data": {
                "NSE_INDEX:Nifty 50": {
                    "last_price": 25661.25,
                    "live_ohlc": {"open": 25600},
                    "prev_ohlc": {"close": 25500},
                }
            }})
    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=ApiClient,
        MarketQuoteV3Api=QuoteApi,
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)
    monkeypatch.setattr(service, "fetch_access_token", lambda: "token-123")
    result = service.fetch_nifty_ohlc()
    assert result["last_price"] == 25661.25
    assert result["instrument_key"] == "NSE_INDEX|Nifty 50"
    assert result["ohlc"] == {"open": 25600}
    assert calls["request"] == ("I1", "NSE_INDEX|Nifty 50")
    assert calls["closed"] is True


@pytest.mark.parametrize("payload, message", [
    ({"data": {}}, "quote missing"),
    ({"data": {"NSE_INDEX:Nifty 50": {}}}, "does not contain last_price"),
])
def test_fetch_nifty_ohlc_rejects_incomplete_response(monkeypatch, payload, message):
    class ApiClient:
        def __init__(self, config): pass
        def close(self): pass
    class QuoteApi:
        def __init__(self, client): pass
        def get_market_quote_ohlc(self, *args, **kwargs):
            return SimpleNamespace(to_dict=lambda: payload)
    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=ApiClient,
        MarketQuoteV3Api=QuoteApi,
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)
    monkeypatch.setattr(service, "fetch_access_token", lambda: "token")
    with pytest.raises(RuntimeError, match=message):
        service.fetch_nifty_ohlc()
