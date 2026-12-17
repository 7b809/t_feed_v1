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
