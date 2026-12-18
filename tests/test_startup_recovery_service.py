from datetime import datetime
from zoneinfo import ZoneInfo

from services import startup_recovery_service as service


TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 18, 10, 5, 28, tzinfo=TZ)


def test_historical_opening_quote_uses_0915_candle_close(monkeypatch):
    monkeypatch.setattr(service, "fetch_intraday_candles", lambda key: [
        ["2026-12-18T09:16:00+05:30", 25660, 25680, 25650, 25670, 1000, 0],
        ["2026-12-18T09:15:00+05:30", 25600, 25670, 25590, 25661.2, 1500, 0],
    ])
    quote = service._historical_opening_quote(
        "2026-12-18", datetime(2026, 12, 18, 9, 15, tzinfo=TZ)
    )
    assert quote["last_price"] == 25661.2
    assert quote["ohlc"]["close"] == 25661.2
    assert quote["price_source"] == "upstox_history_v3_09:15_1m_close"


def test_startup_midday_runs_missing_stages_then_backfills(monkeypatch):
    state = {}
    calls = []
    isolation = {"trading_date": "2026-12-18", "instruments": {"CE": {}, "PE": {}}}

    monkeypatch.setattr(service, "get_daily", lambda date: state.copy())
    def readiness():
        calls.append("readiness")
        state["readiness"] = {"ready": True}
        return {"ready": True, "checks": {}}
    def ohlc(quote_override=None):
        calls.append(("ohlc", quote_override["price_source"]))
        state["ohlc"] = {"last_price": 25000}
        state["strike_calculation"] = {"calculated_strike": 25000}
        return {"calculated_strike": 25000}
    def isolate():
        calls.append("isolation")
        state["isolation"] = {"isolated_strike": 25000}
        return {"websocket_workers": ["xm:index"]}
    monkeypatch.setattr(service, "run_readiness_check", readiness)
    monkeypatch.setattr(service, "run_ohlc_stage", ohlc)
    monkeypatch.setattr(service, "run_isolation_stage", isolate)
    monkeypatch.setattr(service, "fetch_intraday_candles", lambda key: [
        ["2026-12-18T09:15:00+05:30", 25000, 25100, 24900, 25050, 1500, 0]
    ])
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: isolation if "isolation" in state else None)
    monkeypatch.setattr(service, "resume_feeds_from_daily_isolation", lambda: calls.append("resume") or [])
    monkeypatch.setattr(service, "backfill_today_candles", lambda now=None: calls.append("backfill") or {"status": "completed"})

    result = service.run_startup_recovery(NOW)

    assert calls == ["readiness", ("ohlc", "upstox_history_v3_09:15_1m_close"), "isolation", "backfill"]
    assert result["status"] == "recovered"


def test_startup_revalidates_readiness_and_reuses_completed_stages(monkeypatch):
    state = {
        "readiness": {"ready": True},
        "ohlc": {"last_price": 25000},
        "strike_calculation": {"calculated_strike": 25000},
        "isolation": {"isolated_strike": 25000},
    }
    calls = []
    monkeypatch.setattr(service, "get_daily", lambda date: state)
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: {
        "trading_date": "2026-12-18", "instruments": {"CE": {}, "PE": {}}
    })
    monkeypatch.setattr(service, "run_readiness_check", lambda: calls.append("readiness") or {"ready": True, "checks": {}})
    monkeypatch.setattr(service, "run_ohlc_stage", lambda quote_override=None: calls.append("ohlc"))
    monkeypatch.setattr(service, "run_isolation_stage", lambda: calls.append("isolation"))
    monkeypatch.setattr(service, "resume_feeds_from_daily_isolation", lambda: calls.append("resume") or ["worker"])
    monkeypatch.setattr(service, "backfill_today_candles", lambda now=None: calls.append("backfill") or {"status": "completed"})

    result = service.run_startup_recovery(NOW)

    assert calls == ["readiness", "resume", "backfill"]
    assert result["status"] == "recovered"


def test_startup_stops_when_readiness_is_not_ready(monkeypatch):
    calls = []
    monkeypatch.setattr(service, "run_readiness_check", lambda: {"ready": False, "checks": {"upstox_token": False}})
    monkeypatch.setattr(service, "run_ohlc_stage", lambda quote_override=None: calls.append("ohlc"))
    monkeypatch.setattr(service, "run_isolation_stage", lambda: calls.append("isolation"))
    monkeypatch.setattr(service, "backfill_today_candles", lambda now=None: calls.append("backfill"))
    result = service.run_startup_recovery(NOW)
    assert result["status"] == "not_ready"
    assert calls == []


def test_startup_skips_weekends():
    saturday = datetime(2026, 12, 19, 10, 0, tzinfo=TZ)
    assert service.run_startup_recovery(saturday)["status"] == "non_trading_weekday"


def test_startup_before_readiness_time_does_not_run_market_workflow():
    before_open = datetime(2026, 12, 18, 8, 55, tzinfo=TZ)
    assert service.run_startup_recovery(before_open)["status"] == "before_readiness_window"
