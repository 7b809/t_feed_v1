from datetime import datetime
from zoneinfo import ZoneInfo

from services.index_candle_service import fetch_merged_one_minute_candles


class FakeHistoryApi:
    def __init__(self):
        self.historical_calls = []
        self.intraday_calls = 0

    def get_historical_candle_data1(self, instrument_key, unit, interval, to_date, from_date):
        self.historical_calls.append((instrument_key, unit, interval, to_date, from_date))
        return {"data": {"candles": [[f"{from_date}T09:15:00+05:30", 100, 102, 99, 101, 1000, 0]]}}

    def get_intra_day_candle_data(self, instrument_key, unit, interval):
        self.intraday_calls += 1
        return {"data": {"candles": [
            ["2026-11-30T10:14:00+05:30", 101, 103, 100, 102, 100, 0],
            ["2026-11-30T10:15:00+05:30", 102, 104, 101, 103, 100, 0],
        ]}}


def test_candle_service_fetches_11_calendar_days_in_max_7_day_batches_and_drops_partial():
    api = FakeHistoryApi()
    now = datetime(2026, 11, 30, 10, 15, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
    result = fetch_merged_one_minute_candles(
        "NSE_FO|123", lookback_days=11, now=now, history_api=api
    )
    assert len(api.historical_calls) == 2
    assert api.historical_calls[0][3:] == ("2026-11-25", "2026-11-19")
    assert api.historical_calls[1][3:] == ("2026-11-29", "2026-11-26")
    assert api.intraday_calls == 1
    assert result["historical_candle_count"] == 2
    assert result["intraday_candle_count"] == 2
    assert len(result["confirmed_candles"]) == 3
    assert result["confirmed_candles"][-1]["timestamp"] == "2026-11-30T10:14:00+05:30"
