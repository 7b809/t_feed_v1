from datetime import datetime
from zoneinfo import ZoneInfo

from services import candle_collection_service as service


TZ = ZoneInfo("Asia/Kolkata")
ISOLATION = {
    "trading_date": "2026-12-17",
    "instruments": {
        "CE": {"instrument_key": "NSE_FO|CE1", "trading_symbol": "NIFTY 25700 CE 22 DEC 26"},
        "PE": {"instrument_key": "NSE_FO|PE1", "trading_symbol": "NIFTY 25700 PE 22 DEC 26"},
    },
}


def test_collects_index_and_both_selected_options_and_saves_each(monkeypatch):
    now = datetime(2026, 12, 17, 9, 20, 10, tzinfo=TZ)
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: ISOLATION)
    requested = []
    monkeypatch.setattr(service, "fetch_instruments_ohlc", lambda keys: requested.extend(keys) or {
        key: {"last_price": 100, "live_ohlc": {"close": 100}, "prev_ohlc": {"close": 99}}
        for key in keys
    })
    saved = []
    monkeypatch.setattr(service, "save_instrument_candle", lambda **kwargs: saved.append(kwargs) or f"/tmp/{kwargs['trading_symbol']}.json")

    result = service.run_candles_stage(now)

    assert requested == ["NSE_INDEX|Nifty 50", "NSE_FO|CE1", "NSE_FO|PE1"]
    assert result["status"] == "completed"
    assert result["saved_count"] == 3
    assert len(saved) == 3
    assert saved[0]["candle_end"] == datetime(2026, 12, 17, 9, 20, tzinfo=TZ)
    assert saved[0]["candle_start"] == datetime(2026, 12, 17, 9, 19, tzinfo=TZ)


def test_skips_when_today_isolation_is_not_available(monkeypatch):
    now = datetime(2026, 12, 17, 9, 20, 10, tzinfo=TZ)
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: None)
    monkeypatch.setattr(service, "fetch_instruments_ohlc", lambda keys: (_ for _ in ()).throw(AssertionError("must not fetch")))
    assert service.run_candles_stage(now)["status"] == "awaiting_today_isolation"


def test_stops_after_market_close_grace_window(monkeypatch):
    now = datetime(2026, 12, 17, 15, 40, 11, tzinfo=TZ)
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: ISOLATION)
    monkeypatch.setattr(service, "fetch_instruments_ohlc", lambda keys: (_ for _ in ()).throw(AssertionError("must not fetch")))
    assert service.run_candles_stage(now)["status"] == "outside_market_window"


def test_allows_final_completed_minute_at_market_close_plus_ten_seconds(monkeypatch):
    now = datetime(2026, 12, 17, 15, 40, 10, tzinfo=TZ)
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: ISOLATION)
    monkeypatch.setattr(service, "fetch_instruments_ohlc", lambda keys: {key: {"last_price": 100} for key in keys})
    monkeypatch.setattr(service, "save_instrument_candle", lambda **kwargs: "/tmp/candle.json")
    assert service.run_candles_stage(now)["saved_count"] == 3


def test_backfill_today_candles_fetches_completed_history_for_each_selected_instrument(monkeypatch):
    now = datetime(2026, 12, 17, 10, 5, 28, tzinfo=TZ)
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: ISOLATION)
    requested = []
    def fetch(key):
        requested.append(key)
        return [
            ["2026-12-17T09:15:00+05:30", 100, 105, 99, 103, 1200, 0],
            ["2026-12-17T10:04:00+05:30", 103, 106, 102, 105, 1500, 0],
            # This candle is not complete at 10:05:28 and must not be saved.
            ["2026-12-17T10:05:00+05:30", 105, 107, 104, 106, 900, 0],
            ["2026-12-16T15:39:00+05:30", 90, 91, 89, 90, 500, 0],
        ]
    monkeypatch.setattr(service, "fetch_intraday_candles", fetch)
    saved = []
    monkeypatch.setattr(service, "save_historical_candle", lambda **kwargs: saved.append(kwargs) or "/tmp/candle.json")

    result = service.backfill_today_candles(now)

    assert requested == ["NSE_INDEX|Nifty 50", "NSE_FO|CE1", "NSE_FO|PE1"]
    assert result["status"] == "completed"
    assert len(saved) == 6
    assert all(item["candle_start"].date().isoformat() == "2026-12-17" for item in saved)
    assert all(item["candle_start"].strftime("%H:%M") in {"09:15", "10:04"} for item in saved)


def test_backfill_today_candles_skips_when_today_isolation_missing(monkeypatch):
    now = datetime(2026, 12, 17, 10, 5, 28, tzinfo=TZ)
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: None)
    monkeypatch.setattr(service, "fetch_intraday_candles", lambda key: (_ for _ in ()).throw(AssertionError("must not fetch")))
    assert service.backfill_today_candles(now)["status"] == "awaiting_today_isolation"
