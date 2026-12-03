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


def signal(kind, stamp="2026-11-30T15:34:00+05:30"):
    return {"signal_type": kind, "price": 100.0, "time": stamp}


def payload(
    ce, pe, index=None, *, index_status="SUCCESS", index_history=None,
    ce_history=None, pe_history=None,
):
    return {
        "status": "SUCCESS",
        "underlying": {
            "instrument_key": "NSE_INDEX|Nifty 50",
            "symbol": "NIFTY",
            "spot_price": 25950,
            "normalized_strike": 25950,
            "last_signal": index,
            "signal_history": index_history,
            "supertrend_status": index_status,
        },
        "expiry_used": "2026-12-01",
        "contracts": {
            "CE": {
                "contract": {"trading_symbol": "NIFTY 25950 CE"},
                "last_signal": ce,
                "signal_history": ce_history,
            },
            "PE": {
                "contract": {"trading_symbol": "NIFTY 25950 PE"},
                "last_signal": pe,
                "signal_history": pe_history,
            },
        },
    }


def test_three_instrument_majority_rules_use_only_fresh_directional_votes():
    fresh_index_bullish = {"eligible": True, "signal_type": "BULLISH", "freshness": "FRESH"}
    previous_ce_bearish = {"eligible": False, "signal_type": "BEARISH", "freshness": "PREVIOUS"}
    fresh_pe_bearish = {"eligible": True, "signal_type": "BEARISH", "freshness": "FRESH"}

    # Requested example: NIFTY bullish + PE bearish both vote for CE.
    # The previous CE bearish signal remains visible but is not counted.
    assert service._select_option_side(
        fresh_index_bullish, previous_ce_bearish, fresh_pe_bearish
    ) == ("CE", "TWO_OF_THREE_CONFIRMATION_CE")

    fresh_index_bearish = {"eligible": True, "signal_type": "BEARISH", "freshness": "FRESH"}
    fresh_ce_bearish = {"eligible": True, "signal_type": "BEARISH", "freshness": "FRESH"}
    previous_pe_bullish = {"eligible": False, "signal_type": "BULLISH", "freshness": "PREVIOUS"}
    assert service._select_option_side(
        fresh_index_bearish, fresh_ce_bearish, previous_pe_bullish
    ) == ("PE", "TWO_OF_THREE_CONFIRMATION_PE")

    fresh_pe_bullish = {"eligible": True, "signal_type": "BULLISH", "freshness": "FRESH"}
    assert service._select_option_side(
        fresh_index_bearish, fresh_ce_bearish, fresh_pe_bullish
    ) == ("PE", "THREE_OF_THREE_CONFIRMATION_PE")


def test_one_fresh_vote_is_not_enough_to_trade():
    fresh_index = {"eligible": True, "signal_type": "BULLISH", "freshness": "FRESH"}
    no_ce = {"eligible": False, "signal_type": None, "freshness": "NO_SIGNAL"}
    no_pe = {"eligible": False, "signal_type": None, "freshness": "NO_SIGNAL"}
    assert service._select_option_side(fresh_index, no_ce, no_pe) == (
        None, "INSUFFICIENT_FRESH_CONFIRMATIONS"
    )


def test_two_fresh_votes_that_disagree_produce_no_trade():
    fresh_index = {"eligible": True, "signal_type": "BULLISH", "freshness": "FRESH"}  # CE
    fresh_ce = {"eligible": True, "signal_type": "BEARISH", "freshness": "FRESH"}  # PE
    no_pe = {"eligible": False, "signal_type": None, "freshness": "NO_SIGNAL"}
    assert service._select_option_side(fresh_index, fresh_ce, no_pe) == (
        None, "NO_DIRECTIONAL_MAJORITY"
    )


def test_no_fresh_votes_produce_no_trade():
    previous = {"eligible": False, "signal_type": "BULLISH", "freshness": "PREVIOUS"}
    unavailable = {"eligible": False, "signal_type": "BEARISH", "freshness": "UNAVAILABLE"}
    assert service._select_option_side(previous, unavailable, previous) == (
        None, "INSUFFICIENT_FRESH_CONFIRMATIONS"
    )


def test_telegram_decision_includes_vote_counts_and_nonfresh_exclusions():
    signals = {
        "INDEX": {"eligible": True, "signal_type": "BULLISH", "freshness": "FRESH"},
        "CE": {"eligible": False, "signal_type": "BEARISH", "freshness": "PREVIOUS"},
        "PE": {"eligible": True, "signal_type": "BEARISH", "freshness": "FRESH"},
    }
    summary = service._collect_directional_votes(signals)
    message = service._telegram_message(
        now=RUN_AT,
        status="ORDER_SUBMITTED",
        signals=signals,
        decision={
            "option_type": "CE",
            "rule": "TWO_OF_THREE_CONFIRMATION_CE",
            "vote_summary": summary,
            "signal_windows": {},
        },
    )
    assert "Fresh votes: CE 2/3 · PE 0/3" in message
    assert "NIFTY → CE" in message
    assert "ATM CE → NOT COUNTED (PREVIOUS)" in message
    assert "ATM PE → CE" in message

def test_signals_must_be_current_day_and_inside_the_configured_window():
    start, end = service.time(15, 30, 10), service.time(15, 39, 10)
    good = service._evaluate_leg(
        "CE", payload(signal("BULLISH", "2026-11-30T15:38:00+05:30"), None),
        trade_date=RUN_AT.date(), now=RUN_AT, window_start=start, window_end=end,
    )
    stale = service._evaluate_leg(
        "CE", payload(signal("BULLISH", "2026-11-30T15:29:00+05:30"), None),
        trade_date=RUN_AT.date(), now=RUN_AT, window_start=start, window_end=end,
    )
    previous_day = service._evaluate_leg(
        "CE", payload(signal("BULLISH", "2026-11-27T15:20:00+05:30"), None),
        trade_date=RUN_AT.date(), now=RUN_AT, window_start=start, window_end=end,
    )
    assert good["eligible"]
    assert good["confirmed_at"] == "2026-11-30T15:39:00+05:30"
    assert stale["reason"] == "OUTSIDE_SIGNAL_WINDOW"
    assert previous_day["reason"] == "SIGNAL_NOT_FROM_TODAY"


def test_daily_task_executes_selected_side_without_external_api_token(monkeypatch):
    monkeypatch.setattr(service, "INDEX_SIGNAL_AUTO_TRADE_ENABLED", True)
    monkeypatch.setattr(service, "TRADING_ENABLED", True)
    monkeypatch.setattr(service, "get_index_ce_pe_supertrend", lambda key, **kwargs: payload(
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
    monkeypatch.setattr(service, "get_index_ce_pe_supertrend", lambda key, **kwargs: payload(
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



def test_index_window_signal_contributes_a_vote_to_the_option_majority(monkeypatch):
    monkeypatch.setattr(service, "INDEX_SIGNAL_AUTO_TRADE_ENABLED", True)
    monkeypatch.setattr(service, "TRADING_ENABLED", True)
    index_signal = signal("BEARISH", "2026-11-30T15:25:00+05:30")
    ce_signal = signal("BULLISH", "2026-11-30T15:34:00+05:30")
    pe_signal = signal("BEARISH", "2026-11-30T15:35:00+05:30")
    monkeypatch.setattr(
        service,
        "get_index_ce_pe_supertrend",
        lambda key, **kwargs: payload(ce_signal, pe_signal, index_signal),
    )
    calls = []
    monkeypatch.setattr(
        service,
        "place_option_orders_by_budget",
        lambda **kwargs: calls.append(kwargs) or {
            "status": "SUCCESS",
            "selected_instrument": {"trading_symbol": "NIFTY 25950 CE"},
            "budget_range": {"min": 60, "max": 70},
            "successful_orders": 1,
            "failed_orders": 0,
            "placement_results": [],
        },
    )
    result = service.run_daily_index_signal_auto_trade(now=RUN_AT, state_collection=FakeCollection())
    assert result["signals"]["INDEX"]["eligible"] is True
    assert result["signals"]["INDEX"]["signal_type"] == "BEARISH"
    assert result["signals"]["CE"]["eligible"] is True
    assert result["signals"]["PE"]["eligible"] is True
    assert result["decision"]["option_type"] == "CE"
    assert result["decision"]["vote_summary"]["vote_counts"] == {"CE": 2, "PE": 1}
    assert result["decision"]["vote_summary"]["votes"]["CE"] == ["CE", "PE"]
    assert result["decision"]["vote_summary"]["votes"]["PE"] == ["INDEX"]
    assert calls[0]["option_type"] == "CE"


def test_index_signal_outside_index_window_is_reported_as_previous_but_not_required():
    index_signal = signal("BULLISH", "2026-11-30T15:19:00+05:30")
    evaluated = service._evaluate_underlying(
        payload(None, None, index_signal), trade_date=RUN_AT.date(), now=RUN_AT,
        window_start=service.time(15, 20, 10), window_end=service.time(15, 29, 10),
    )
    assert evaluated["signal_type"] == "BULLISH"
    assert evaluated["eligible"] is False
    assert evaluated["freshness"] == "PREVIOUS"
    assert evaluated["reason"] == "OUTSIDE_SIGNAL_WINDOW"


def test_confirmation_time_respects_both_configured_windows():
    index_start, index_end = service.time(15, 20, 10), service.time(15, 29, 10)
    option_start, option_end = service.time(15, 30, 10), service.time(15, 39, 10)
    for stamp, start, end in (
        ("2026-11-30T15:19:10+05:30", index_start, index_end),
        ("2026-11-30T15:28:10+05:30", index_start, index_end),
        ("2026-11-30T15:29:10+05:30", option_start, option_end),
        ("2026-11-30T15:38:10+05:30", option_start, option_end),
    ):
        result = service._evaluate_signal(
            "TEST", signal("BULLISH", stamp), trade_date=RUN_AT.date(), now=RUN_AT,
            window_start=start, window_end=end,
        )
        assert result["eligible"] is True


def test_15_39_candle_is_not_confirmed_by_15_39_10_run():
    not_yet_closed = service._evaluate_signal(
        "CE", signal("BULLISH", "2026-11-30T15:39:00+05:30"),
        trade_date=RUN_AT.date(), now=RUN_AT,
        window_start=service.time(15, 30, 10), window_end=service.time(15, 39, 10),
    )
    assert not_yet_closed["eligible"] is False
    assert not_yet_closed["freshness"] == "UNVERIFIED"
    assert not_yet_closed["reason"] == "SIGNAL_NOT_YET_CONFIRMED"


def test_missing_or_unavailable_index_signal_is_reported_separately():
    no_signal = service._evaluate_underlying(
        payload(None, None), trade_date=RUN_AT.date(), now=RUN_AT,
        window_start=service.time(15, 20, 10), window_end=service.time(15, 29, 10),
    )
    unavailable = service._evaluate_underlying(
        payload(None, None, index_status="UNAVAILABLE"), trade_date=RUN_AT.date(), now=RUN_AT,
        window_start=service.time(15, 20, 10), window_end=service.time(15, 29, 10),
    )
    assert no_signal["freshness"] == "NO_SIGNAL"
    assert unavailable["freshness"] == "UNAVAILABLE"

def test_latest_in_window_transition_is_not_hidden_by_newer_outside_window_index_signal():
    in_window = signal("BEARISH", "2026-11-30T15:25:00+05:30")
    after_window = signal("BULLISH", "2026-11-30T15:31:00+05:30")
    result = service._evaluate_underlying(
        payload(None, None, after_window, index_history=[in_window, after_window]),
        trade_date=RUN_AT.date(),
        now=RUN_AT,
        window_start=service.time(15, 20, 10),
        window_end=service.time(15, 29, 10),
    )
    assert result["signal_type"] == "BEARISH"
    assert result["time"] == "2026-11-30T15:25:00+05:30"
    assert result["eligible"] is True
    assert result["freshness"] == "FRESH"


def test_latest_outside_window_signal_is_reported_when_no_history_is_fresh():
    earlier = signal("BEARISH", "2026-11-30T15:16:00+05:30")
    latest = signal("BULLISH", "2026-11-30T15:31:00+05:30")
    result = service._evaluate_underlying(
        payload(None, None, latest, index_history=[earlier, latest]),
        trade_date=RUN_AT.date(),
        now=RUN_AT,
        window_start=service.time(15, 20, 10),
        window_end=service.time(15, 29, 10),
    )
    assert result["signal_type"] == "BULLISH"
    assert result["freshness"] == "PREVIOUS"
    assert result["reason"] == "OUTSIDE_SIGNAL_WINDOW"




def test_latest_in_window_option_transition_is_selected_from_option_history():
    in_window = signal("BULLISH", "2026-11-30T15:34:00+05:30")
    after_window = signal("BEARISH", "2026-11-30T15:40:00+05:30")
    result = service._evaluate_leg(
        "CE",
        payload(after_window, None, ce_history=[in_window, after_window]),
        trade_date=RUN_AT.date(),
        now=RUN_AT,
        window_start=service.time(15, 30, 10),
        window_end=service.time(15, 39, 10),
    )
    assert result["signal_type"] == "BULLISH"
    assert result["eligible"] is True
    assert result["freshness"] == "FRESH"


def test_telegram_report_uses_nifty_fallback_when_underlying_metadata_is_missing():
    message = service._telegram_message(
        now=RUN_AT,
        status="NO_TRADE",
        signals={},
        snapshot={},
        decision={
            "option_type": None,
            "rule": "INSUFFICIENT_FRESH_CONFIRMATIONS",
            "vote_summary": service._collect_directional_votes({}),
            "signal_windows": {},
        },
    )
    assert "Underlying: <b>NIFTY</b>" in message
    assert "Votes: NIFTY → NOT COUNTED (NO_SIGNAL)" in message

