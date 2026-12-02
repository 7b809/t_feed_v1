from __future__ import annotations

import json

from services import isolation_telegram_service as telegram
from services import sandbox_order_service as order_service


def _summary():
    isolated = {
        "leg_role": "isolated", "instrument_key": "NSE_FO|42749",
        "trading_symbol": "NIFTY 25650 PE 08 DEC 26", "option_type": "PE",
    }
    opposite = {
        "leg_role": "opposite", "instrument_key": "NSE_FO|42747",
        "trading_symbol": "NIFTY 25650 CE 08 DEC 26", "option_type": "CE",
    }
    return {"status": "finalized", "signals": [{
        "trade_date_ist": "2026-12-02", "signal_id": "d9145c710f85d2ca1aaaf0de",
        "interval": "1m", "signal": "SELL", "leg_role": "isolated",
        "signal_time_ist": "2026-12-02T15:32:00+05:30", "close_price": 188.60,
        "calculation": {"atr_period": 10, "multiplier": 3.0},
        "instruments": {"isolated": isolated, "opposite": opposite},
    }]}


def test_order_success_sends_execution_notification_and_never_duplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(order_service, "ISOLATED_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(order_service, "SANDBOX_ORDERS_ENABLED", True)
    placed, notifications = [], []
    monkeypatch.setattr(
        order_service, "place_sandbox_order",
        lambda payload: placed.append(payload) or {"status": "success", "data": {"order_id": "SBX-123"}},
    )
    monkeypatch.setattr(
        order_service, "notify_sandbox_order_placed",
        lambda context, **kwargs: notifications.append((context, kwargs)) or {"group": True, "private": True},
    )
    service = order_service.SandboxOrderService()
    result = service.place_for_final_summary(_summary())

    assert result["status"] == "placed"
    assert result["telegram_notification"]["status"] == "delivered"
    assert len(placed) == len(notifications) == 1
    context, kwargs = notifications[0]
    assert context["signal"] == "SELL"
    assert context["signal_role"] == "isolated"
    assert context["selected_role"] == "opposite"
    assert context["selected_leg"]["instrument_key"] == "NSE_FO|42747"
    assert context["signal_close_price"] == 188.60
    assert kwargs == {"send_group": True, "send_private": True}
    state = json.loads((tmp_path / "sandbox_order_state.json").read_text(encoding="utf-8"))
    assert state["status"] == "placed"
    assert state["telegram_notification"]["group_delivered"] is True
    assert state["telegram_notification"]["private_delivered"] is True

    repeated = service.place_for_final_summary(_summary())
    assert repeated["status"] == "already_attempted"
    assert len(placed) == len(notifications) == 1


def test_failed_group_delivery_retries_without_resubmitting_order(tmp_path, monkeypatch):
    monkeypatch.setattr(order_service, "ISOLATED_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(order_service, "SANDBOX_ORDERS_ENABLED", True)
    placed, notification_calls = [], []
    monkeypatch.setattr(
        order_service, "place_sandbox_order",
        lambda payload: placed.append(payload) or {"status": "success"},
    )

    def notify(context, **kwargs):
        notification_calls.append(kwargs)
        return {"group": False, "private": True} if len(notification_calls) == 1 else {"group": True, "private": True}

    monkeypatch.setattr(order_service, "notify_sandbox_order_placed", notify)
    service = order_service.SandboxOrderService()
    first = service.place_for_final_summary(_summary())
    second = service.place_for_final_summary(_summary())

    assert first["status"] == "placed"
    assert second["status"] == "already_attempted"
    assert len(placed) == 1
    assert notification_calls == [
        {"send_group": True, "send_private": True},
        {"send_group": True, "send_private": False},
    ]


def test_sandbox_order_notification_contains_strategy_mapping_and_order_details(monkeypatch):
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_ENABLED", True)
    monkeypatch.setattr(telegram, "TELEGRAM_GROUP_CHAT_ID", "-100123")
    monkeypatch.setattr(telegram, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(telegram, "TELEGRAM_CHAT_ID", "private")
    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(telegram, "CHART_BASE_URL", "https://example.test")
    sent = []

    class Response:
        def raise_for_status(self):
            return None

    def fake_post(url, json, timeout):
        sent.append(json)
        return Response()

    monkeypatch.setattr(telegram.requests, "post", fake_post)
    context = {
        "trade_date_ist": "2026-12-02",
        "execution_time_ist": "2026-12-02T15:38:10+05:30",
        "signal": "SELL", "signal_role": "isolated",
        "signal_leg": {"instrument_key": "NSE_FO|42749", "trading_symbol": "NIFTY 25650 PE 08 DEC 26"},
        "signal_time_ist": "2026-12-02T15:32:00+05:30", "signal_close_price": 188.60,
        "signal_interval": "1m", "signal_id": "d9145c710f85d2ca1aaaf0de",
        "selected_role": "opposite",
        "selected_leg": {
            "instrument_key": "NSE_FO|42747",
            "trading_symbol": "NIFTY 25650 CE 08 DEC 26", "option_type": "CE",
        },
        "option_type": "ce", "calculation": {"atr_period": 10, "multiplier": 3.0},
        "response": {"data": {"order_id": "SBX-123", "status": "placed"}},
    }
    outcomes = telegram.notify_sandbox_order_placed(context)

    assert outcomes == {"group": True, "private": True}
    assert [item["chat_id"] for item in sent] == ["-100123", "private"]
    group, private = sent[0]["text"], sent[1]["text"]
    assert "SANDBOX ORDER PLACED" in group
    assert "03:38:10 PM IST" in group
    assert "SELL signal" in group and "order on opposite leg" in group
    assert "ATR 10" in group and "NIFTY 25650 CE 08 DEC 26" in group
    assert "SBX-123" in group
    assert "188.60" in private and "NSE_FO|42747" in private
    assert sent[0]["parse_mode"] == "HTML"
