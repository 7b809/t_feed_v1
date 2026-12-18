from types import SimpleNamespace

import pytest

from services import fetch_ohlc as service


def _mock_upstox(monkeypatch, payload):
    class ApiClient:
        def __init__(self, config):
            pass
        # Deliberately no close(): matches the generated SDK ApiClient interface.
    class QuoteApi:
        def __init__(self, client):
            pass
        def get_market_quote_ohlc(self, *args, **kwargs):
            return SimpleNamespace(to_dict=lambda: payload)
    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=ApiClient,
        MarketQuoteV3Api=QuoteApi,
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)
    monkeypatch.setattr(service, "fetch_access_token", lambda: "token")


def test_fetch_nifty_ohlc_works_with_sdk_client_without_close(monkeypatch):
    calls = {}
    class ApiClient:
        def __init__(self, config):
            calls["token"] = config.access_token
        # Deliberately no close().
    class QuoteApi:
        def __init__(self, client):
            pass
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


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"data": {}}, "quote missing"),
        ({"data": {"NSE_INDEX:Nifty 50": {}}}, "does not contain last_price"),
        ({"data": {"NSE_INDEX:Nifty 50": {"last_price": None}}}, "does not contain last_price"),
    ],
)
def test_fetch_nifty_ohlc_rejects_incomplete_response(monkeypatch, payload, message):
    _mock_upstox(monkeypatch, payload)
    with pytest.raises(RuntimeError, match=message):
        service.fetch_nifty_ohlc()


@pytest.mark.parametrize("invalid_price", ["not-a-number", True, 0, -1, float("nan"), float("inf")])
def test_fetch_nifty_ohlc_rejects_invalid_last_price(monkeypatch, invalid_price):
    _mock_upstox(monkeypatch, {"data": {"NSE_INDEX:Nifty 50": {"last_price": invalid_price}}})
    with pytest.raises(RuntimeError, match="contains invalid last_price"):
        service.fetch_nifty_ohlc()


def test_fetch_instruments_ohlc_batches_and_matches_upstox_response_keys(monkeypatch):
    calls = {}
    class ApiClient:
        def __init__(self, config):
            calls["token"] = config.access_token
        # Deliberately no close().
    class QuoteApi:
        def __init__(self, client):
            pass
        def get_market_quote_ohlc(self, interval, instrument_key):
            calls["request"] = (interval, instrument_key)
            return SimpleNamespace(to_dict=lambda: {"data": {
                "NSE_INDEX:Nifty 50": {"last_price": 25000},
                "NSE_FO:CE1": {"last_price": 100},
                "NSE_FO:PE1": {"last_price": 90},
            }})
    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=ApiClient,
        MarketQuoteV3Api=QuoteApi,
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)
    monkeypatch.setattr(service, "fetch_access_token", lambda: "token-batch")

    keys = ["NSE_INDEX|Nifty 50", "NSE_FO|CE1", "NSE_FO|PE1"]
    result = service.fetch_instruments_ohlc(keys)

    assert calls["request"] == ("I1", ",".join(keys))
    assert result == {
        "NSE_INDEX|Nifty 50": {"last_price": 25000},
        "NSE_FO|CE1": {"last_price": 100},
        "NSE_FO|PE1": {"last_price": 90},
    }


def test_fetch_intraday_candles_uses_history_v3_one_minute_api(monkeypatch):
    calls = {}
    class ApiClient:
        def __init__(self, config):
            calls["token"] = config.access_token
    class HistoryApi:
        def __init__(self, client):
            pass
        def get_intra_day_candle_data(self, instrument_key, unit, interval):
            calls["request"] = (instrument_key, unit, interval)
            return SimpleNamespace(to_dict=lambda: {"data": {"candles": [
                ["2026-12-18T09:15:00+05:30", 100, 105, 99, 103, 1200, 0]
            ]}})
    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=ApiClient,
        HistoryV3Api=HistoryApi,
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)
    monkeypatch.setattr(service, "fetch_access_token", lambda: "token")
    candles = service.fetch_intraday_candles("NSE_INDEX|Nifty 50")
    assert calls["request"] == ("NSE_INDEX|Nifty 50", "minutes", "1")
    assert candles[0][4] == 103


def test_fetch_instruments_ohlc_requires_at_least_one_key():
    with pytest.raises(ValueError, match="At least one instrument_key"):
        service.fetch_instruments_ohlc([])
