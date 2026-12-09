from __future__ import annotations
import json
import pytest
from types import SimpleNamespace
from sandbox_services import sandbox_order_execution_service as module


@pytest.fixture(autouse=True)
def _disable_telegram_http(monkeypatch, tmp_path):
    """Keep Telegram notifications out of sandbox HTTP request mocks.

    The production services intentionally use the shared requests package.
    Patching module.requests.post therefore also patches Telegram's
    requests.post. Stub the imported notifier at this service boundary so
    these tests count only sandbox placement/exit requests and never send
    real Telegram messages.
    """
    monkeypatch.setattr(module, "send_private_isolation_html", lambda message: True)
    monkeypatch.setenv("SANDBOX_ORDERS_AUDIT_DIR", str(tmp_path / "sandbox_orders"))
from sandbox_services.sandbox_order_execution_service import SandboxOrderExecutionService, monitor_sandbox_order_tick

def _plan():
    return {
        "trade_date_ist":"2026-12-08","isolation_id":"2026-12-08__NSE_FO|42760","interval":"1m",
        "first_signal":{"signal":"buy","confirmed_time":"2026-12-08T09:31:00+05:30"},
        "signal_source":{"instrument_key":"NSE_FO|42760"},
        "target":{"instrument_key":"NSE_FO|42760","trading_symbol":"NIFTY26D0827800CE","option_type":"CE"},
        "calculation":{"stop_loss":39.55,"target_price":96.50},
        "execution":{"mode":"sandbox_only","order_placed":False},
    }

def _sample_response(execution_status="REJECTED", filled_quantity=0, average_price=0.0,
                    rejection_reason="You need to add Rs. 3984.91 in your account to place this trade."):
    detail={"order_id":"261209000167441","status":"rejected" if execution_status=="REJECTED" else ("partially_filled" if execution_status in {"PARTIALLY_FILLED","PARTIAL"} else "complete"),
        "instrument_token":"NSE_FO|52842","trading_symbol":"NIFTY26D1526500CE","transaction_type":"BUY",
        "quantity":130,"average_price":average_price,"filled_quantity":filled_quantity,
        "pending_quantity":max(0,130-filled_quantity)}
    if rejection_reason: detail["rejection_reason"]=rejection_reason
    return {"status":"SUCCESS","mode":"EXECUTE","underlying_key":"NSE_INDEX|Nifty 50","underlying_symbol":"NIFTY",
        "underlying_ltp":25892.85,"expiry_requested":None,"expiry_keyword":"next_week","expiry_used":"2026-12-15",
        "option_type":"CE","execution_settings":{"transaction_type":"BUY","product":"D","order_type":"MARKET",
        "lot":2,"validity":"DAY","is_amo":False,"slice_order":True},
        "budget_range":{"min":30.0,"max":60.0,"basis":"option_contract_market_data_ltp"},
        "matching_contracts_count":4,"selected_contracts_count":1,"max_orders":1,
        "contracts_missing_ltp_count":0,"invalid_contract_rows":0,"successful_orders":1,"failed_orders":0,
        "placement_results":[{"sequence":1,"instrument_key":"NSE_FO|52842","trading_symbol":"NIFTY 26500 CE 15 DEC 26",
        "option_type":"CE","strike_price":26500.0,"selected_ltp":30.6,"required_margin":3978.0,"status":"SUCCESS",
        "step":None,"error":None,"placement_status":"ACCEPTED","execution_status":execution_status,
        "order_response":{"status":"placed","placement_status":"ACCEPTED","execution_status":execution_status,
        "order_ids":["261209000167441"],"order_details":[detail],"quantity_mode":"LOTS","requested_lots":2,
        "resolved_lot_size":65,"quantity":130}}]}

def _response(body,status=200):
    return SimpleNamespace(status_code=status,json=lambda:body,text=json.dumps(body))

def _config(monkeypatch,enabled=True):
    values={"SANDBOX_BASE_URL":"https://sandbox.example","SANDBOX_API_KEY":"secret",
    "SANDBOX_ORDERS_ENABLED":enabled,"SANDBOX_UNDERLYING_KEY":"NSE_INDEX|Nifty 50",
    "SANDBOX_BUDGET_MIN":30,"SANDBOX_BUDGET_MAX":60,"SANDBOX_LOT":1,
    "SANDBOX_HTTP_TIMEOUT_SECONDS":5}
    for key,value in values.items(): monkeypatch.setattr(module,key,value)

def test_nested_rejected_execution_is_not_an_open_position(tmp_path, monkeypatch):
    _config(monkeypatch)
    monkeypatch.setenv("SANDBOX_ORDERS_AUDIT_DIR",str(tmp_path/"data"/"sandbox_orders"))
    raw=_sample_response()
    monkeypatch.setattr(module.requests,"post",lambda *a,**k:_response(raw))
    path=tmp_path/"plan.json"; result=SandboxOrderExecutionService(tmp_path).place_for_plan(_plan(),path)
    assert result["api_status"]=="SUCCESS" and result["successful_orders"]==1
    assert result["placement_accepted"] is True and result["placement_status"]=="ACCEPTED"
    assert result["execution_status"]=="REJECTED" and result["order_id"]=="261209000167441"
    assert result["filled_quantity"]==0 and result["average_price"]==0.0
    assert result["position_open"] is False and result["order_placed"] is False
    assert result["placement_state"]=="execution_rejected"
    assert "add Rs. 3984.91" in result["rejection_reason"]
    saved=json.loads(path.read_text()); assert saved["execution"]["response"]==raw
    assert saved["execution"]["normalized_response"]["schema_version"]=="1.0.0"
    audit=json.loads((tmp_path/"data"/"sandbox_orders"/f"{result['internal_order_id']}.json").read_text())
    assert audit["requests"][0]["response_payload"]==raw
    assert audit["requests"][0]["normalized_response"]["execution_status"]=="REJECTED"
    monkeypatch.setenv("ISOLATED_DATA_DIR",str(tmp_path))
    pp=tmp_path/"sandbox_services"/"20261208"/"2026-12-08__NSE_FO_42760_1m.json"
    pp.parent.mkdir(parents=True); pp.write_text(json.dumps(saved))
    rec={"trade_date_ist":"2026-12-08","isolation_id":"2026-12-08__NSE_FO|42760"}
    assert monitor_sandbox_order_tick(rec,"NSE_FO|42760",{"ltp":39.0,"stale":False})["state"]=="no_filled_position"


def test_partial_fill_creates_only_filled_position(tmp_path,monkeypatch):
    _config(monkeypatch)
    raw=_sample_response("PARTIALLY_FILLED",65,30.6,None)
    monkeypatch.setattr(module.requests,"post",lambda *a,**k:_response(raw))
    result=SandboxOrderExecutionService(tmp_path).place_for_plan(_plan(),tmp_path/"plan.json")
    assert result["placement_accepted"] is True and result["execution_status"]=="PARTIALLY_FILLED"
    assert result["filled_quantity"]==65 and result["position_open"] is True
    assert result["order_placed"] is True and result["placement_state"]=="partially_filled"
    assert result["order_id"]=="261209000167441"


def test_http_422_response_is_archived_with_validation_body(tmp_path, monkeypatch):
    _config(monkeypatch)
    monkeypatch.setenv("SANDBOX_ORDERS_AUDIT_DIR", str(tmp_path / "data" / "sandbox_orders"))
    error_body = {"detail": [{"loc": ["body", "lot"], "msg": "Field required", "type": "missing"}]}
    calls = []
    monkeypatch.setattr(
        module.requests, "post",
        lambda *a, **k: calls.append(1) or _response(error_body, 422),
    )
    path = tmp_path / "422.json"
    service = SandboxOrderExecutionService(tmp_path)
    result = service.place_for_plan(_plan(), path)
    service.place_for_plan(json.loads(path.read_text()), path)
    assert calls == [1]
    assert result["http_status"] == 422
    assert result["placement_state"] == "VALIDATION_REJECTED"
    assert result["order_placed"] is False
    assert result["validation_error"] == error_body["detail"]
    audit_path = tmp_path / "data" / "sandbox_orders" / f"{result['internal_order_id']}.json"
    audit = json.loads(audit_path.read_text())
    assert audit["requests"][0]["http_status"] == 422
    assert audit["requests"][0]["response_payload"] == error_body
    assert audit["requests"][0]["request_payload"]["api_token"] == "[REDACTED]"



def test_supertrend_tags_are_readable_deterministic_and_within_schema_limit():
    plan = _plan()
    service = SandboxOrderExecutionService()
    buy_tag = service._tag(plan)
    assert buy_tag.startswith("st_b_27800_1m_")
    assert len(buy_tag) <= 20
    assert service._tag(plan) == buy_tag
    assert buy_tag == "st_b_27800_1m_0931"

    plan["first_signal"]["confirmed_time"] = "2026-12-08T13:54:00+05:30"
    assert service._tag(plan) == "st_b_27800_1m_1354"

    plan["first_signal"]["signal"] = "sell"
    plan["target"]["strike"] = 27800
    sell_tag = service._tag(plan)
    assert sell_tag.startswith("st_s_27800_1m_")
    assert len(sell_tag) <= 20
    assert sell_tag != buy_tag

    plan["target"]["strike"] = 123456
    assert len(service._tag(plan)) <= 20



def test_strike_is_parsed_after_expiry_not_from_expiry_digits():
    plan = _plan()
    assert SandboxOrderExecutionService._tag(plan).startswith("st_b_27800_1m_")

    plan["target"]["trading_symbol"] = "BANKNIFTY26D0848500PE"
    plan["first_signal"]["signal"] = "sell"
    assert SandboxOrderExecutionService._tag(plan).startswith("st_s_48500_1m_")


def test_requires_exact_placement_contract(tmp_path,monkeypatch):
    _config(monkeypatch)
    monkeypatch.setattr(module.requests,"post",lambda *a,**k:_response(
        {"status":"SUCCESS","order_ids":["123"],"placement_status":"ACCEPTED"}))
    result=SandboxOrderExecutionService(tmp_path).place_for_plan(_plan(),tmp_path/"p.json")
    assert result["order_placed"] is False and result["placement_state"]=="SCHEMA_VALIDATION_FAILED"

def test_invalid_option_type_fails_closed(tmp_path,monkeypatch):
    _config(monkeypatch); calls=[]
    monkeypatch.setattr(module.requests,"post",lambda *a,**k:calls.append(1))
    plan=_plan(); plan["target"]["option_type"]="?"; plan["target"]["trading_symbol"]="NIFTY"
    result=SandboxOrderExecutionService(tmp_path).place_for_plan(plan,tmp_path/"p.json")
    assert result["placement_state"]=="invalid_option_type" and calls==[]

def test_placement_attempt_is_not_retried(tmp_path,monkeypatch):
    _config(monkeypatch); calls=[]
    monkeypatch.setattr(module.requests,"post",lambda *a,**k:calls.append(1) or _response(
        {"order_id":"123","status":"placed","placement_status":"ACCEPTED"}))
    path=tmp_path/"p.json"; service=SandboxOrderExecutionService(tmp_path)
    service.place_for_plan(_plan(),path)
    service.place_for_plan(json.loads(path.read_text()),path)
    assert len(calls)==1

def _write_open_plan(tmp_path):
    path=tmp_path/"sandbox_services"/"20261208"/"2026-12-08__NSE_FO_42760_1m.json"
    path.parent.mkdir(parents=True); plan=_plan()
    plan["execution"].update({"order_placed":True,"position_open":True,"filled_quantity":65,"order_id":"261208000495400"})
    path.write_text(json.dumps(plan)); return path

def test_stop_loss_exit_is_duplicate_proof_and_archived(tmp_path,monkeypatch):
    _config(monkeypatch); monkeypatch.setenv("ISOLATED_DATA_DIR",str(tmp_path))
    path=_write_open_plan(tmp_path); calls=[]; notices=[]
    monkeypatch.setattr(module.requests,"post",lambda url,**kw:calls.append((url,kw["json"])) or _response({"message":"accepted"}))
    monkeypatch.setattr(module,"send_private_isolation_html",lambda msg:notices.append(msg) or True)
    record={"trade_date_ist":"2026-12-08","isolation_id":"2026-12-08__NSE_FO|42760"}
    first=monitor_sandbox_order_tick(record,"NSE_FO|42760",{"ltp":39.5,"stale":False})
    second=monitor_sandbox_order_tick(record,"NSE_FO|42760",{"ltp":39.0,"stale":False})
    assert first["state"]=="exit_response_recorded" and second["state"]=="exit_already_attempted"
    assert len(calls)==1 and calls[0][0].endswith("/api/v1/orders/exit-by-ids")
    assert calls[0][1]["order_ids"]==["261208000495400"]
    saved=json.loads(path.read_text())
    assert saved["execution"]["exit_reason"]=="STOP_LOSS"
    assert saved["execution"]["exit_response"]["message"]=="accepted" and len(notices)==1
    audit_path = tmp_path / "sandbox_orders" / f"{saved['execution']['internal_order_id']}.json"
    audit = json.loads(audit_path.read_text())
    assert [item["request_type"] for item in audit["requests"]] == ["exit"]
    assert audit["requests"][0]["request_url"] == calls[0][0]
    assert audit["requests"][0]["request_payload"]["api_token"] == "[REDACTED]"
    assert audit["requests"][0]["response_payload"]["message"] == "accepted"

def test_target_exit_and_wrong_or_stale_ticks(tmp_path,monkeypatch):
    _config(monkeypatch); monkeypatch.setenv("ISOLATED_DATA_DIR",str(tmp_path))
    path=_write_open_plan(tmp_path); calls=[]
    monkeypatch.setattr(module.requests,"post",lambda *a,**k:calls.append(1) or _response({},204))
    monkeypatch.setattr(module,"send_private_isolation_html",lambda msg:True)
    record={"trade_date_ist":"2026-12-08","isolation_id":"2026-12-08__NSE_FO|42760"}
    assert monitor_sandbox_order_tick(record,"NSE_FO|42761",{"ltp":100,"stale":False})["state"]=="not_signal_source"
    assert monitor_sandbox_order_tick(record,"NSE_FO|42760",{"ltp":100,"stale":True})["state"]=="stale_quote"
    assert monitor_sandbox_order_tick(record,"NSE_FO|42760",{"ltp":96.5,"stale":False})["state"]=="exit_response_recorded"
    assert len(calls)==1 and json.loads(path.read_text())["execution"]["exit_reason"]=="TARGET"

def test_execute_false_is_preview_only(tmp_path,monkeypatch):
    _config(monkeypatch,enabled=False)
    monkeypatch.setattr(module.requests,"post",lambda *a,**k:_response(_sample_response("OPEN",0,0.0,None)))
    result=SandboxOrderExecutionService(tmp_path).place_for_plan(_plan(),tmp_path/"p.json")
    assert result["execute"] is False and result["order_placed"] is False
    assert result["placement_state"]=="preview_only"


def test_non_1m_is_rejected_but_1m_sell_places_opposite_option(tmp_path, monkeypatch):
    _config(monkeypatch)
    calls = []

    def place(url, **kwargs):
        calls.append((url, kwargs["json"]))
        return _response(_sample_response("COMPLETE",130,30.6,None))

    monkeypatch.setattr(module.requests, "post", place)
    service = SandboxOrderExecutionService(tmp_path)

    non_1m = _plan()
    non_1m["interval"] = "15m"
    skipped = service.place_for_plan(non_1m, tmp_path / "15m.json")
    assert skipped["placement_state"] == "not_eligible"

    bearish = _plan()
    bearish["first_signal"]["signal"] = "sell"
    bearish["target"].update({
        "instrument_key": "NSE_FO|42761",
        "trading_symbol": "NIFTY26D0827800PE",
        "option_type": "PE",
        "leg_role": "opposite",
    })
    placed = service.place_for_plan(bearish, tmp_path / "sell.json")

    assert placed["order_placed"] is True
    assert placed["placement_state"] == "filled"
    assert placed["option_type"] == "PE"
    assert len(calls) == 1
    assert calls[0][1]["option_type"] == "PE"
    assert calls[0][1]["execute"] is True


def test_exit_network_error_is_not_retried_on_next_tick(tmp_path, monkeypatch):
    _config(monkeypatch)
    monkeypatch.setenv("ISOLATED_DATA_DIR", str(tmp_path))
    path = _write_open_plan(tmp_path)
    calls = []
    def fail(*args, **kwargs):
        calls.append(1)
        raise module.requests.Timeout("timed out")
    monkeypatch.setattr(module.requests, "post", fail)
    monkeypatch.setattr(module, "send_private_isolation_html", lambda message: True)
    record = {"trade_date_ist": "2026-12-08", "isolation_id": "2026-12-08__NSE_FO|42760"}
    first = monitor_sandbox_order_tick(record, "NSE_FO|42760", {"ltp": 39.0, "stale": False})
    second = monitor_sandbox_order_tick(record, "NSE_FO|42760", {"ltp": 38.0, "stale": False})
    assert first["state"] == "exit_outcome_unknown"
    assert second["state"] == "exit_already_attempted"
    assert len(calls) == 1
    assert json.loads(path.read_text())["execution"]["exit_request_attempted"] is True


def test_private_sandbox_notifier_targets_private_chat_only(monkeypatch):
    from services import isolation_telegram_service as telegram
    destinations = []
    monkeypatch.setattr(telegram, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setattr(telegram, "TELEGRAM_CHAT_ID", "private-chat")
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_ENABLED", True)
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_CHAT_ID", "group-chat")
    monkeypatch.setattr(telegram, "_post_html", lambda chat_id, message, label:
                        destinations.append((chat_id, label)) or True)
    assert telegram.send_private_isolation_html("sandbox order")
    assert destinations == [("private-chat", "sandbox-private")]
