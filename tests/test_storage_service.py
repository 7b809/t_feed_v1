import json

from services import storage_service


def test_save_isolated_instruments_writes_json_atomically(tmp_path, monkeypatch):
    target = tmp_path / "isolated" / "instruments_data.json"
    monkeypatch.setattr(storage_service, "ISOLATED_STORAGE_FILE", target)
    document = {"trading_date": "2026-12-17", "instruments": {"CE": {"instrument_key": "NSE_FO|1"}}}
    result = storage_service.save_isolated_instruments(document)
    assert result == str(target)
    assert json.loads(target.read_text(encoding="utf-8")) == document
    assert not target.with_suffix(".json.tmp").exists()


def test_save_isolated_instruments_serializes_datetime(tmp_path, monkeypatch):
    from datetime import datetime
    target = tmp_path / "snapshot.json"
    monkeypatch.setattr(storage_service, "ISOLATED_STORAGE_FILE", target)
    storage_service.save_isolated_instruments({"created_at": datetime(2026, 12, 17, 9, 0)})
    assert "2026-12-17T09:00:00" in target.read_text(encoding="utf-8")


def test_save_instrument_candle_appends_daily_history_and_deduplicates(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(storage_service, "CANDLES_STORAGE_DIR", tmp_path)
    tz = ZoneInfo("Asia/Kolkata")
    candle_args = dict(
        trading_symbol="NIFTY 25700 CE 22 DEC 26",
        instrument_key="NSE_FO|CE1",
        trading_date="2026-12-17",
        candle_start=datetime(2026, 12, 17, 9, 19, tzinfo=tz),
        candle_end=datetime(2026, 12, 17, 9, 20, tzinfo=tz),
        requested_at=datetime(2026, 12, 17, 9, 20, 10, tzinfo=tz),
        quote={"last_price": 100, "live_ohlc": {"close": 100}, "prev_ohlc": {"close": 99}},
    )
    path = storage_service.save_instrument_candle(**candle_args)
    storage_service.save_instrument_candle(**candle_args)
    saved = json.loads((tmp_path / "NIFTY 25700 CE 22 DEC 26.json").read_text(encoding="utf-8"))
    assert path.endswith(".json")
    assert len(saved["candles"]) == 1
    assert saved["candles"][0]["completed_ohlc"] == {"close": 99}


def test_save_instrument_candle_resets_when_trading_date_changes(tmp_path, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(storage_service, "CANDLES_STORAGE_DIR", tmp_path)
    common = dict(
        trading_symbol="NIFTY",
        instrument_key="NSE_INDEX|Nifty 50",
        candle_start=datetime(2026, 12, 17, 9, 19),
        candle_end=datetime(2026, 12, 17, 9, 20),
        requested_at=datetime(2026, 12, 17, 9, 20, 10),
        quote={"live_ohlc": {"close": 1}},
    )
    storage_service.save_instrument_candle(trading_date="2026-12-17", **common)
    storage_service.save_instrument_candle(trading_date="2026-12-18", **common)
    saved = json.loads((tmp_path / "NIFTY.json").read_text(encoding="utf-8"))
    assert saved["trading_date"] == "2026-12-18"
    assert len(saved["candles"]) == 1


def test_save_historical_candle_is_idempotent_and_uses_history_source(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(storage_service, "CANDLES_STORAGE_DIR", tmp_path)
    start = datetime(2026, 12, 18, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    args = dict(
        trading_symbol="NIFTY",
        instrument_key="NSE_INDEX|Nifty 50",
        trading_date="2026-12-18",
        candle_start=start,
        requested_at=datetime(2026, 12, 18, 10, 5, tzinfo=ZoneInfo("Asia/Kolkata")),
        ohlc={"open": 100, "high": 105, "low": 99, "close": 103},
        volume=1200,
        open_interest=0,
    )
    path = storage_service.save_historical_candle(**args)
    storage_service.save_historical_candle(**args)
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    assert len(document["candles"]) == 1
    candle = document["candles"][0]
    assert candle["candle_end"] == "2026-12-18T09:16:00+05:30"
    assert candle["completed_ohlc_source"] == "upstox_intraday_history"
    assert candle["completed_ohlc"]["close"] == 103
