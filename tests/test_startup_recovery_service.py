from datetime import datetime
from zoneinfo import ZoneInfo

from services import startup_recovery_service as service


TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 18, 10, 5, 28, tzinfo=TZ)


def test_startup_midday_runs_missing_stages_then_backfills(monkeypatch):
    state = {}
    calls = []
    isolation = {"trading_date": "2026-12-18", "instruments": {"CE": {}, "PE": {}}}

    monkeypatch.setattr(service, "get_daily", lambda date: state.copy())
    def readiness():
        calls.append("readiness")
        state["readiness"] = {"ready": True}
        return {"ready": True, "checks": {}}
    def ohlc():
        calls.append("ohlc")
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
    monkeypatch.setattr(service, "load_isolated_instruments", lambda: isolation if "isolation" in state else None)
    monkeypatch.setattr(service, "resume_feeds_from_daily_isolation", lambda: calls.append("resume") or [])
    monkeypatch.setattr(service, "backfill_today_candles", lambda now=None: calls.append("backfill") or {"status": "completed"})

    result = service.run_startup_recovery(NOW)

    assert calls == ["readiness", "ohlc", "isolation", "backfill"]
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
    monkeypatch.setattr(service, "run_ohlc_stage", lambda: calls.append("ohlc"))
    monkeypatch.setattr(service, "run_isolation_stage", lambda: calls.append("isolation"))
    monkeypatch.setattr(service, "resume_feeds_from_daily_isolation", lambda: calls.append("resume") or ["worker"])
    monkeypatch.setattr(service, "backfill_today_candles", lambda now=None: calls.append("backfill") or {"status": "completed"})

    result = service.run_startup_recovery(NOW)

    assert calls == ["readiness", "resume", "backfill"]
    assert result["status"] == "recovered"


def test_startup_stops_when_readiness_is_not_ready(monkeypatch):
    calls = []
    monkeypatch.setattr(service, "run_readiness_check", lambda: {"ready": False, "checks": {"upstox_token": False}})
    monkeypatch.setattr(service, "run_ohlc_stage", lambda: calls.append("ohlc"))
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
