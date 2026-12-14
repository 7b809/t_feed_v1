from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from services.tradeedge.market_data import fetch_tradeedge_candles, fetch_tradeedge_intraday_candles


class FakeResponse:
    def __init__(self, candles):
        self.data = {"candles": candles}


class FakeSDK:
    calls = []
    historical_candles = []
    intraday_candles = []

    class Configuration:
        access_token = None

    class ApiClient:
        def __init__(self, configuration):
            self.configuration = configuration

    class HistoryV3Api:
        def __init__(self, client):
            self.client = client

        def get_historical_candle_data1(self, instrument_key, unit, interval, to_date, from_date):
            FakeSDK.calls.append(("historical", instrument_key, unit, interval, to_date, from_date))
            return FakeResponse(FakeSDK.historical_candles)

        def get_intra_day_candle_data(self, instrument_key, unit, interval):
            FakeSDK.calls.append(("intraday", instrument_key, unit, interval))
            return FakeResponse(FakeSDK.intraday_candles)


@pytest.fixture(autouse=True)
def reset_fake_sdk():
    FakeSDK.calls = []
    FakeSDK.historical_candles = []
    FakeSDK.intraday_candles = []


def test_historical_requests_are_batched_in_maximum_seven_calendar_days():
    now = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    fetch_tradeedge_candles(
        "NSE_INDEX|Nifty 50",
        lookback_days=15,
        now=now,
        sdk_module=FakeSDK,
        token_getter=lambda: "test-token",
    )

    historical = [call for call in FakeSDK.calls if call[0] == "historical"]
    assert len(historical) == 2
    assert historical[0][4:] == ("2026-12-06", "2026-11-30")
    assert historical[1][4:] == ("2026-12-13", "2026-12-07")
    for call in historical:
        to_date = datetime.fromisoformat(call[4]).date()
        from_date = datetime.fromisoformat(call[5]).date()
        assert (to_date - from_date).days + 1 <= 7
    assert FakeSDK.calls[-1] == ("intraday", "NSE_INDEX|Nifty 50", "minutes", "1")


def test_intraday_candles_are_normalized_and_returned():
    now = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    FakeSDK.intraday_candles = [
        ["2026-12-14T09:15:00+05:30", 25000, 25020, 24990, 25010, 1200, 0],
        ["invalid-timestamp", 1, 2, 0, 1, 1, 0],
    ]

    candles = fetch_tradeedge_candles(
        "NSE_INDEX|Nifty 50",
        lookback_days=1,
        now=now,
        sdk_module=FakeSDK,
        token_getter=lambda: "test-token",
    )

    assert len(candles) == 1
    assert candles[0] == {
        "timestamp": "2026-12-14T09:15:00+05:30",
        "open": 25000.0,
        "high": 25020.0,
        "low": 24990.0,
        "close": 25010.0,
        "volume": 1200.0,
    }


def test_intraday_response_overwrites_duplicate_minute():
    now = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    duplicate = ["2026-12-14T09:15:00+05:30", 10, 12, 9, 11, 100, 0]
    FakeSDK.historical_candles = [duplicate]
    FakeSDK.intraday_candles = [
        ["2026-12-14T09:15:00+05:30", 10, 15, 9, 14, 150, 0]
    ]

    candles = fetch_tradeedge_candles(
        "NSE_INDEX|Nifty 50",
        lookback_days=2,
        now=now,
        sdk_module=FakeSDK,
        token_getter=lambda: "test-token",
    )

    assert len(candles) == 1
    assert candles[0]["high"] == 15.0
    assert candles[0]["close"] == 14.0
    assert candles[0]["volume"] == 150.0


def test_missing_access_token_fails_closed():
    now = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    with pytest.raises(RuntimeError, match="No Upstox access token"):
        fetch_tradeedge_candles(
            "NSE_INDEX|Nifty 50",
            lookback_days=1,
            now=now,
            sdk_module=FakeSDK,
            token_getter=lambda: None,
        )


def test_historical_batch_error_identifies_exact_date_window():
    class BrokenSDK(FakeSDK):
        class HistoryV3Api:
            def __init__(self, client):
                pass

            def get_historical_candle_data1(self, *args):
                raise RuntimeError("upstream unavailable")

            def get_intra_day_candle_data(self, *args):
                return FakeResponse([])

    now = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    with pytest.raises(RuntimeError, match="from=2026-12-12 to=2026-12-13"):
        fetch_tradeedge_candles(
            "NSE_INDEX|Nifty 50",
            lookback_days=3,
            now=now,
            sdk_module=BrokenSDK,
            token_getter=lambda: "test-token",
        )



def test_intraday_poll_uses_only_intraday_endpoint_and_normalizes_candles():
    FakeSDK.intraday_candles = [
        ["2026-12-14T09:15:00+05:30", 25000, 25020, 24990, 25010, 1200, 0],
    ]

    candles = fetch_tradeedge_intraday_candles(
        "NSE_INDEX|Nifty 50",
        sdk_module=FakeSDK,
        token_getter=lambda: "test-token",
    )

    assert len(candles) == 1
    assert candles[0]["close"] == 25010.0
    assert FakeSDK.calls == [
        ("intraday", "NSE_INDEX|Nifty 50", "minutes", "1")
    ]
