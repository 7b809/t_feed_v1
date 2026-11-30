from datetime import datetime
from zoneinfo import ZoneInfo

from pymongo.errors import DuplicateKeyError

from services import index_signal_auto_trade_service as service


IST = ZoneInfo("Asia/Kolkata")
RUN_AT = datetime(2026, 11, 30, 15, 39, 10, tzinfo=IST)


class FakeCollection:
    def __init__(self):
        self.docs = {}

    def insert_one(self, document):
        if document["_id"] in self.docs:
            raise DuplicateKeyError("duplicate key")
        self.docs[document["_id"]] = dict(document)

    def find_one(self, query):
        return self.docs.get(query["_id"])

    def update_one(self, query, update, upsert=False):
        document = self.docs.get(query["_id"])
        if document and document.get("run_id") == query.get("run_id"):
            document.update(update.get("$set", {}))


def signal(kind, stamp="2026-11-30T15:25:00+05:30"):
    return {"signal_type": kind, "price": 100.0, "time": stamp}


def payload(ce, pe):
    return {
        "status": "SUCCESS",
        "underlying": {
            "instrument_key": "NSE_INDEX|Nifty 50",
            "symbol": "NIFTY",
            "spot_price": 25950,
            "normalized_strike": 25950,
        },
        "expiry_used": "2026-12-01",
        "contracts": {
            "CE": {"contract": {"trading_symbol": "NIFTY 25950 CE"}, "last_signal": ce},
            "PE": {"contract": {"trading_symbol": "NIFTY 25950 PE"}, "last_signal": pe},
        },
    }


def test_direction_rules_choose_ce_or_pe_only_for_clear_bullish_side():
    assert service._select_option_side(
        {"eligible": True, "signal_type": "BULLISH"},
        {"eligible": True, "signal_type": "BEARISH"},
    )[0] == "CE"
    assert service._select_option_side(
        {"eligible": True, "signal_type": "BEARISH"},
        {"eligible": True, "signal_type": "BULLISH"},
    )[0] == "PE"
    assert service._select_option_side(
        {"eligible": True, "signal_type": "BEARISH"},
        {"eligible": False},
    )[0] is None
    assert service._select_option_side(
        {"eligible": True, "signal_type": "BULLISH"},
        {"eligible": True, "signal_type": "BULLISH"},
    )[0] is None


def test_signals_must_be_current_day_and_inside_the_configured_window():
    start, end = service.time(15, 0), service.time(15, 39)
    good = service._evaluate_leg(
        "CE", payload(signal("BULLISH"), None), trade_date=RUN_AT.date(),
        now=RUN_AT, window_start=start, window_end=end,
    )
    stale = service._evaluate_leg(
        "CE", payload(signal("BULLISH", "2026-11-30T14:59:00+05:30"), None),
        trade_date=RUN_AT.date(), now=RUN_AT, window_start=start, window_end=end,
    )
    previous_day = service._evaluate_leg(
        "CE", payload(signal("BULLISH", "2026-11-27T15:20:00+05:30"), None),
        trade_date=RUN_AT.date(), now=RUN_AT, window_start=start, window_end=end,
    )
    assert good["eligible"]
    assert stale["reason"] == "OUTSIDE_SIGNAL_WINDOW"
    assert previous_day["reason"] == "SIGNAL_NOT_FROM_TODAY"


def test_daily_task_executes_selected_side_without_external_api_token(monkeypatch):
    monkeypatch.setattr(service, "INDEX_SIGNAL_AUTO_TRADE_ENABLED", True)
    monkeypatch.setattr(service, "TRADING_ENABLED", True)
    monkeypatch.setattr(service, "get_index_ce_pe_supertrend", lambda key: payload(
        signal("BULLISH"), signal("BEARISH")
    ))
    calls = []
    result_payload = {
        "status": "SUCCESS",
        "selected_instrument": {"trading_symbol": "NIFTY 25950 CE"},
        "budget_range": {"min": 60, "max": 70},
        "successful_orders": 1,
        "failed_orders": 0,
        "placement_results": [],
    }
    monkeypatch.setattr(
        service, "place_option_orders_by_budget",
        lambda **kwargs: calls.append(kwargs) or result_payload,
    )
    collection = FakeCollection()
    result = service.run_daily_index_signal_auto_trade(now=RUN_AT, state_collection=collection)
    assert result["task_status"] == "ORDER_SUBMITTED"
    assert calls[0]["option_type"] == "CE"
    assert calls[0]["execute"] is True
    assert calls[0]["expiry"] == "2026-12-01"
    assert calls[0]["max_orders"] == 1
    assert "api_token" not in calls[0]
    assert collection.docs["2026-11-30"]["status"] == "ORDER_SUBMITTED"


def test_trading_kill_switch_blocks_order_submission(monkeypatch):
    monkeypatch.setattr(service, "INDEX_SIGNAL_AUTO_TRADE_ENABLED", True)
    monkeypatch.setattr(service, "TRADING_ENABLED", False)
    monkeypatch.setattr(service, "get_index_ce_pe_supertrend", lambda key: payload(
        signal("BULLISH"), signal("BEARISH")
    ))
    monkeypatch.setattr(
        service, "place_option_orders_by_budget",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("order should be blocked")),
    )
    result = service.run_daily_index_signal_auto_trade(now=RUN_AT, state_collection=FakeCollection())
    assert result["task_status"] == "BLOCKED"
    assert result["decision"]["option_type"] == "CE"


def test_existing_daily_record_prevents_a_second_attempt(monkeypatch):
    monkeypatch.setattr(service, "INDEX_SIGNAL_AUTO_TRADE_ENABLED", True)
    collection = FakeCollection()
    collection.docs["2026-11-30"] = {"_id": "2026-11-30", "status": "ORDER_SUBMITTED"}
    monkeypatch.setattr(
        service, "get_index_ce_pe_supertrend",
        lambda *_: (_ for _ in ()).throw(AssertionError("must not fetch after daily claim")),
    )
    result = service.run_daily_index_signal_auto_trade(now=RUN_AT, state_collection=collection)
    assert result["task_status"] == "ALREADY_PROCESSED"
