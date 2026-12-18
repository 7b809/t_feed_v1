from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from services import isolation_service as service


NOW = datetime(2026, 12, 17, 9, 18, 10, tzinfo=ZoneInfo("Asia/Kolkata"))
OPTIONS = [
    {"instrument_key": "CE25700", "trading_symbol": "NIFTY 25700 CE 22 DEC 26"},
    {"instrument_key": "PE25700", "trading_symbol": "NIFTY 25700 PE 22 DEC 26"},
]


def test_ohlc_stage_requires_readiness_and_persists_strike(monkeypatch):
    monkeypatch.setattr(service, "_now", lambda: NOW)
    monkeypatch.setattr(service, "_require_readiness", lambda date: {"readiness": {"ready": True}})
    monkeypatch.setattr(service, "fetch_nifty_ohlc", lambda: {
        "instrument_key": "NSE_INDEX|Nifty 50", "last_price": 25661.2,
        "ohlc": {"open": 1}, "previous_ohlc": {"close": 2},
    })
    updates, events = [], []
    monkeypatch.setattr(service, "update_daily", lambda *args: updates.append(args))
    monkeypatch.setattr(service, "record_event", lambda *args: events.append(args))
    result = service.run_ohlc_stage()
    assert result["calculated_strike"] == 25700
    assert result["price_source"] == "live_market_quote"
    assert updates[0][1]["workflow_status"] == "strike_calculated"
    assert events[0][1] == "nifty_ohlc_fetched_and_strike_calculated"


def test_ohlc_stage_accepts_historical_recovery_quote(monkeypatch):
    monkeypatch.setattr(service, "_now", lambda: NOW)
    monkeypatch.setattr(service, "_require_readiness", lambda date: {"readiness": {"ready": True}})
    monkeypatch.setattr(service, "fetch_nifty_ohlc", lambda: (_ for _ in ()).throw(AssertionError("live quote must not be used")))
    updates = []
    monkeypatch.setattr(service, "update_daily", lambda *args: updates.append(args))
    monkeypatch.setattr(service, "record_event", lambda *args: None)
    result = service.run_ohlc_stage(quote_override={
        "instrument_key": "NSE_INDEX|Nifty 50",
        "last_price": 25661.2,
        "ohlc": {"open": 25600, "high": 25670, "low": 25590, "close": 25661.2},
        "price_source": "upstox_history_v3_09:15_1m_close",
    })
    assert result["calculated_strike"] == 25700
    assert result["price_source"] == "upstox_history_v3_09:15_1m_close"
    assert updates[0][1]["ohlc"]["price_source"] == "upstox_history_v3_09:15_1m_close"


def test_ohlc_stage_records_failure_and_reraises(monkeypatch):
    monkeypatch.setattr(service, "_now", lambda: NOW)
    monkeypatch.setattr(service, "_require_readiness", lambda date: (_ for _ in ()).throw(RuntimeError("not ready")))
    updates, events = [], []
    monkeypatch.setattr(service, "update_daily", lambda *args: updates.append(args))
    monkeypatch.setattr(service, "record_event", lambda *args: events.append(args))
    with pytest.raises(RuntimeError, match="not ready"):
        service.run_ohlc_stage()
    assert updates[0][1]["workflow_status"] == "ohlc_failed"
    assert events[0][1] == "ohlc_stage_failed"


def test_isolation_stage_saves_then_starts_feeds_and_notifies(monkeypatch):
    monkeypatch.setattr(service, "_now", lambda: NOW)
    daily = {
        "readiness": {"ready": True},
        "strike_calculation": {"calculated_strike": 25700, "calculated_at": NOW},
        "ohlc": {"last_price": 25661.2, "requested_at": NOW},
    }
    monkeypatch.setattr(service, "_require_readiness", lambda date: daily)
    monkeypatch.setattr(service, "fetch_nifty_option_instruments", lambda: {
        "status": "completed", "instruments": OPTIONS, "instrument_count": 2,
        "processed_count": 2, "failed_count": 0,
    })
    monkeypatch.setattr(service, "save_isolated_instruments", lambda doc: "/tmp/instruments_data.json")
    updates, events, feeds, messages = [], [], [], []
    monkeypatch.setattr(service, "update_daily", lambda *args: updates.append(args))
    monkeypatch.setattr(service, "record_event", lambda *args: events.append(args))
    monkeypatch.setattr(service, "start_isolated_instrument_feeds", lambda doc: feeds.append(doc) or ["xm:idx", "st:idx"])
    class Telegram:
        def send_isolation(self, document): messages.append(document)
    monkeypatch.setattr(service, "TelegramService", Telegram)
    result = service.run_isolation_stage()
    assert result["isolated_strike"] == 25700
    assert result["storage_file"] == "/tmp/instruments_data.json"
    assert result["websocket_workers"] == ["xm:idx", "st:idx"]
    assert feeds and messages
    assert any(event[1] == "websocket_feed_workers_started" for event in events)


def test_isolation_stage_does_not_start_feeds_when_storage_fails(monkeypatch):
    monkeypatch.setattr(service, "_now", lambda: NOW)
    daily = {
        "readiness": {"ready": True},
        "strike_calculation": {"calculated_strike": 25700, "calculated_at": NOW},
        "ohlc": {"last_price": 25661.2, "requested_at": NOW},
    }
    monkeypatch.setattr(service, "_require_readiness", lambda date: daily)
    monkeypatch.setattr(service, "fetch_nifty_option_instruments", lambda: {"instruments": OPTIONS})
    monkeypatch.setattr(service, "save_isolated_instruments", lambda doc: (_ for _ in ()).throw(OSError("disk full")))
    feed_calls = []
    monkeypatch.setattr(service, "start_isolated_instrument_feeds", lambda doc: feed_calls.append(doc))
    monkeypatch.setattr(service, "update_daily", lambda *args: None)
    monkeypatch.setattr(service, "record_event", lambda *args: None)
    with pytest.raises(OSError, match="disk full"):
        service.run_isolation_stage()
    assert feed_calls == []


def test_ohlc_and_isolation_prerequisite_rejects_missing_readiness(monkeypatch):
    monkeypatch.setattr(service, "get_daily", lambda date: None)
    with pytest.raises(RuntimeError, match="readiness checks did not pass"):
        service._require_readiness("2026-12-17")
