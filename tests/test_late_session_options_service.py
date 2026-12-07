from datetime import datetime, date
from zoneinfo import ZoneInfo

from services import late_session_options_service as service

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 8, 15, 39, 10, tzinfo=IST)


def sig(kind, stamp):
    return {"signal_type": kind, "price": 100.0, "time": stamp}


def test_analysis_object_uses_full_contract_trading_symbols_from_metadata():
    signals = {
        "INDEX": {"signal_type": "BULLISH", "price": 25759.05, "time": "2026-12-07T14:46:00+05:30"},
        "CE": {"signal_type": "BULLISH", "price": 41.55, "time": "2026-12-07T14:44:00+05:30"},
        "PE": {"signal_type": "BEARISH", "price": 162.25, "time": "2026-12-07T14:45:00+05:30"},
    }
    underlying = {"symbol": "NIFTY"}
    contracts = {
        "CE": {"contract": {"trading_symbol": "NIFTY 25800 CE 10 DEC 26"}},
        "PE": {"contract": {"trading_symbol": "NIFTY 25800 PE 10 DEC 26"}},
    }

    assert service._build_analysis_object(signals, underlying, contracts) == {
        "nifty_symbol": "NIFTY",
        "nifty_signal": "BULLISH",
        "nifty_price": 25759.05,
        "nifty_time": "2026-12-07T14:46:00+05:30",
        "atm_ce_symbol": "NIFTY 25800 CE 10 DEC 26",
        "atm_ce_signal": "BULLISH",
        "atm_ce_price": 41.55,
        "atm_ce_time": "2026-12-07T14:44:00+05:30",
        "atm_pe_symbol": "NIFTY 25800 PE 10 DEC 26",
        "atm_pe_signal": "BEARISH",
        "atm_pe_price": 162.25,
        "atm_pe_time": "2026-12-07T14:45:00+05:30",
    }


def test_strict_ce_and_pe_setups_require_all_three_confirmations():
    ce = {
        "INDEX": {"eligible": True, "signal_type": "BULLISH"},
        "CE": {"eligible": True, "signal_type": "BULLISH"},
        "PE": {"eligible": True, "signal_type": "BEARISH"},
    }
    pe = {
        "INDEX": {"eligible": True, "signal_type": "BEARISH"},
        "CE": {"eligible": True, "signal_type": "BEARISH"},
        "PE": {"eligible": True, "signal_type": "BULLISH"},
    }
    assert service._strict_setup(ce) == ("CE", "TRIPLE_CONFIRMATION_CE")
    assert service._strict_setup(pe) == ("PE", "TRIPLE_CONFIRMATION_PE")


def test_two_of_three_is_not_enough_for_late_session_strategy():
    signals = {
        "INDEX": {"eligible": True, "signal_type": "BULLISH"},
        "CE": {"eligible": True, "signal_type": "BULLISH"},
        "PE": {"eligible": False, "signal_type": "NO_SIGNAL"},
    }
    assert service._strict_setup(signals) == (None, "INSUFFICIENT_FRESH_CONFIRMATIONS")


def test_signal_confirmation_uses_closed_one_minute_candle():
    result = service._evaluate_one_signal(
        "CE", [sig("BULLISH", "2026-12-08T15:38:00+05:30")], None,
        trade_date=NOW.date(), now=NOW,
        start=service.time(15, 0), end=service.time(15, 39),
    )
    assert result["eligible"] is True
    assert result["confirmed_at"] == "2026-12-08T15:39:00+05:30"


def test_unclosed_or_out_of_window_signal_does_not_count():
    unclosed = service._evaluate_one_signal(
        "CE", [sig("BULLISH", "2026-12-08T15:39:00+05:30")], None,
        trade_date=NOW.date(), now=NOW,
        start=service.time(15, 0), end=service.time(15, 39),
    )
    out_of_window = service._evaluate_one_signal(
        "INDEX", [sig("BULLISH", "2026-12-08T15:30:00+05:30")], None,
        trade_date=NOW.date(), now=NOW,
        start=service.time(15, 0), end=service.time(15, 29),
    )
    assert unclosed["eligible"] is False
    assert unclosed["reason"] == "CANDLE_NOT_CLOSED"
    assert out_of_window["eligible"] is False
    assert out_of_window["reason"] == "OUTSIDE_CONFIGURED_WINDOW"


def test_previous_trading_day_midpoint_uses_latest_available_prior_date():
    candles = [
        {"timestamp": "2026-12-04T15:29:00+05:30", "high": 100, "low": 80},
        {"timestamp": "2026-12-07T15:29:00+05:30", "high": 120, "low": 90},
        {"timestamp": "2026-12-08T09:15:00+05:30", "high": 125, "low": 115},
    ]
    target = service._previous_day_summary(candles, date(2026, 12, 8))
    assert target["date"] == "2026-12-07"
    assert target["high"] == 120
    assert target["low"] == 90
    assert target["midpoint"] == 105


def test_nse_expiry_and_non_expiry_cutoffs_from_effective_date():
    assert service._market_close("2026-12-08", date(2026, 12, 8)) == (
        service.time(15, 30), "EXPIRY_DAY_CUTOFF"
    )
    assert service._market_close("2026-12-10", date(2026, 12, 8)) == (
        service.time(15, 45), "NORMAL_DERIVATIVES_CUTOFF"
    )
    assert service._market_close("2026-12-04", date(2026, 12, 4)) == (
        service.time(15, 40), "PREVIOUS_SCHEDULE"
    )


def test_late_report_message_states_report_only_position_boundary():
    message = service._telegram_message(NOW, {
        "status": "CE_SETUP_CONFIRMED",
        "snapshot": {},
        "signals": {},
        "targets": {},
        "decision": {"side": "CE", "entry_status": "ENTRY_CANDIDATE_CONFIRMED_REPORT_ONLY"},
        "market_close": "15:45:00",
        "market_close_rule": "NORMAL_DERIVATIVES_CUTOFF",
    })
    assert "LATE-SESSION OPTIONS STRATEGY REPORT" in message
    assert "Position status: <b>NOT_TRACKED</b>" in message
    assert "does not confirm an order" in message
    assert "09:16 IST" in message

def test_original_scheduler_task_catches_its_failure_without_running_late_report(monkeypatch):
    from services import index_signal_auto_trade_scheduler as scheduler
    calls = []
    def fail_original():
        calls.append("original")
        raise RuntimeError("simulated primary workflow failure")
    monkeypatch.setattr(scheduler, "run_daily_index_signal_auto_trade", fail_original)
    monkeypatch.setattr(scheduler, "run_late_session_options_report", lambda: calls.append("late"))
    scheduler._run_scheduled_task()
    assert calls == ["original"]


def test_late_scheduler_task_catches_its_failure_independently(monkeypatch):
    from services import index_signal_auto_trade_scheduler as scheduler
    calls = []
    def fail_late():
        calls.append("late")
        raise RuntimeError("simulated late report failure")
    monkeypatch.setattr(scheduler, "run_late_session_options_report", fail_late)
    scheduler._run_late_session_report_task()
    assert calls == ["late"]
