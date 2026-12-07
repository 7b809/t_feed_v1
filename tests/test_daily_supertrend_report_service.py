from datetime import datetime
from zoneinfo import ZoneInfo

from pymongo.errors import DuplicateKeyError

from services import daily_supertrend_report_service as reports


IST = ZoneInfo("Asia/Kolkata")


class FakeReportCollection:
    name = "daily_supertrend_signal_reports"

    def __init__(self):
        self.documents = {}

    def insert_one(self, document):
        if document["_id"] in self.documents:
            raise DuplicateKeyError("duplicate report date")
        self.documents[document["_id"]] = document
        return type("InsertResult", (), {"inserted_id": document["_id"]})()


def sample_inputs():
    evaluated_at = datetime(2026, 12, 3, 15, 39, 10, tzinfo=IST)
    signals = {
        "INDEX": {
            "instrument": "INDEX", "signal_type": "BULLISH",
            "freshness": "PREVIOUS", "eligible": False, "price": 25605.35,
            "time": "2026-12-03T15:07:00+05:30",
            "confirmed_at": "2026-12-03T15:08:00+05:30",
            "reason": "OUTSIDE_SIGNAL_WINDOW",
        },
        "CE": {
            "instrument": "CE", "signal_type": "BULLISH",
            "freshness": "PREVIOUS", "eligible": False, "price": 188.3,
            "time": "2026-12-03T15:06:00+05:30",
            "confirmed_at": "2026-12-03T15:07:00+05:30",
            "reason": "OUTSIDE_SIGNAL_WINDOW",
        },
        "PE": {
            "instrument": "PE", "signal_type": "BULLISH",
            "freshness": "PREVIOUS", "eligible": False, "price": 153.25,
            "time": "2026-12-03T15:29:00+05:30",
            "confirmed_at": "2026-12-03T15:30:00+05:30",
            "reason": "OUTSIDE_SIGNAL_WINDOW",
        },
    }
    snapshot = {
        "underlying": {
            "symbol": "NIFTY",
            "instrument_key": "NSE_INDEX|Nifty 50",
            "spot_price": 25648.5,
            "normalized_strike": 25650,
        },
        "expiry_used": "2026-12-08",
        "contracts": {
            "CE": {"contract": {"trading_symbol": "NIFTY 25650 CE"}},
            "PE": {"contract": {"trading_symbol": "NIFTY 25650 PE"}},
        },
    }
    vote_summary = {
        "vote_counts": {"CE": 0, "PE": 0},
        "fresh_vote_count": 0,
        "total_instruments": 3,
        "required_votes": 2,
        "by_instrument": [
            {"instrument": "INDEX", "signal_type": "BULLISH", "freshness": "PREVIOUS", "vote": None, "counted": False},
            {"instrument": "CE", "signal_type": "BULLISH", "freshness": "PREVIOUS", "vote": None, "counted": False},
            {"instrument": "PE", "signal_type": "BULLISH", "freshness": "PREVIOUS", "vote": None, "counted": False},
        ],
    }
    decision = {
        "option_type": None,
        "rule": "INSUFFICIENT_FRESH_CONFIRMATIONS",
        "vote_summary": vote_summary,
        "signal_windows": {
            "index": {"start": "15:20:10", "end": "15:29:10"},
            "options": {"start": "15:30:10", "end": "15:39:10"},
            "timezone": "Asia/Kolkata",
        },
        "execution_basis": "FRESH_THREE_INSTRUMENT_MAJORITY",
    }
    outcome = {
        "task_status": "NO_TRADE",
        "trade_date": "2026-12-03",
        "run_id": "test-run",
        "reason": "INSUFFICIENT_FRESH_CONFIRMATIONS",
    }
    return evaluated_at, outcome, signals, snapshot, decision


def test_build_report_entity_preserves_report_and_structured_signal_data():
    evaluated_at, outcome, signals, snapshot, decision = sample_inputs()
    entity = reports.build_daily_report_entity(
        trade_date="2026-12-03",
        evaluated_at=evaluated_at,
        outcome=outcome,
        signals=signals,
        snapshot=snapshot,
        decision=decision,
        execution={},
        report_text="🧭 DAILY SUPERTREND SIGNAL REPORT",
        environment="LIVE",
    )

    assert entity["_id"] == "2026-12-03"
    assert entity["task_status"] == "NO_TRADE"
    assert entity["market_snapshot"]["spot"] == 25648.5
    assert entity["market_snapshot"]["atm_strike"] == 25650
    assert entity["market_snapshot"]["expiry"] == "2026-12-08"
    assert entity["signals"]["nifty"]["freshness"] == "PREVIOUS"
    assert entity["signals"]["atm_ce"]["price"] == 188.3
    assert entity["signals"]["atm_pe"]["confirmed_at"] == "2026-12-03T15:30:00+05:30"
    assert entity["decision"]["fresh_votes"] == {
        "ce": 0, "pe": 0, "total": 3, "counted": 0, "required": 2
    }
    assert entity["decision"]["rule"] == "INSUFFICIENT_FRESH_CONFIRMATIONS"
    assert entity["environment"] == "LIVE"
    assert entity["report_text"] == "🧭 DAILY SUPERTREND SIGNAL REPORT"
    assert entity["created_at"] == evaluated_at
    assert entity["analysis"] == {
        "nifty_symbol": "NIFTY",
        "nifty_signal": "BULLISH",
        "nifty_price": 25605.35,
        "nifty_time": "2026-12-03T15:07:00+05:30",
        "atm_ce_symbol": "NIFTY 25650 CE",
        "atm_ce_signal": "BULLISH",
        "atm_ce_price": 188.3,
        "atm_ce_time": "2026-12-03T15:06:00+05:30",
        "atm_pe_symbol": "NIFTY 25650 PE",
        "atm_pe_signal": "BULLISH",
        "atm_pe_price": 153.25,
        "atm_pe_time": "2026-12-03T15:29:00+05:30",
    }


def test_daily_report_is_insert_only_and_never_overwrites_same_date():
    collection = FakeReportCollection()
    evaluated_at, outcome, signals, snapshot, decision = sample_inputs()
    kwargs = {
        "trade_date": "2026-12-03",
        "evaluated_at": evaluated_at,
        "outcome": outcome,
        "signals": signals,
        "snapshot": snapshot,
        "decision": decision,
        "execution": {},
        "report_text": "Original report",
        "environment": "LIVE",
        "collection": collection,
    }

    assert reports.persist_daily_report(**kwargs) is True
    assert reports.persist_daily_report(**{**kwargs, "report_text": "Replacement"}) is False
    assert collection.documents["2026-12-03"]["report_text"] == "Original report"
    assert len(collection.documents) == 1
