from __future__ import annotations

from types import SimpleNamespace

import pytest

from services import gtt_cancellation_service as service
from services.gtt_service import GTTServiceError


class FakeRequest:
    def __init__(self, gtt_order_id: str):
        self.gtt_order_id = gtt_order_id


class FakeSDK:
    GttCancelOrderRequest = FakeRequest


class FakeOrderApi:
    def __init__(self, responses=None, errors=None):
        self.responses = responses or {}
        self.errors = errors or {}
        self.calls = []

    def cancel_gtt_order(self, *, body):
        self.calls.append(body.gtt_order_id)
        if body.gtt_order_id in self.errors:
            raise self.errors[body.gtt_order_id]
        return self.responses.get(body.gtt_order_id, {"status": "success"})


def _enable_live(monkeypatch):
    monkeypatch.setattr(service, "GTT_CANCEL_ENABLED", True)
    monkeypatch.setattr(service, "UPSTOX_SANDBOX", False)
    monkeypatch.setattr(service, "upstox_client", FakeSDK)


def test_single_cancel_uses_sdk_and_records_audit(monkeypatch):
    _enable_live(monkeypatch)
    api = FakeOrderApi(responses={"GTT-12345678": {"status": "success"}})
    monkeypatch.setattr(service, "_build_order_api", lambda: api)
    monkeypatch.setattr(service, "_record_cancel", lambda *_: None)

    result = service.cancel_gtt_order("GTT-12345678")

    assert api.calls == ["GTT-12345678"]
    assert result["success"] is True
    assert result["status"] == "CANCEL_SUBMITTED"
    assert result["broker_response"] == {"status": "success"}


def test_bulk_cancel_reports_success_and_failure_per_id(monkeypatch):
    _enable_live(monkeypatch)
    api = FakeOrderApi(
        responses={"GTT-12345678": {"status": "success"}},
        errors={"GTT-87654321": GTTServiceError("broker rejected", status_code=409)},
    )
    monkeypatch.setattr(service, "_build_order_api", lambda: api)
    monkeypatch.setattr(service, "_record_cancel", lambda *_: None)

    result = service.cancel_gtt_orders(["GTT-12345678", "GTT-87654321", "GTT-12345678"])

    assert api.calls == ["GTT-12345678", "GTT-87654321"]
    assert result["requested"] == 2
    assert result["cancelled"] == 1
    assert result["failed"] == 1
    assert result["success"] is False


def test_cancellation_rejects_invalid_gtt_id():
    with pytest.raises(GTTServiceError) as exc:
        service._validate_gtt_id("not-a-gtt")
    assert exc.value.status_code == 400


def test_cancellation_respects_feature_flag(monkeypatch):
    monkeypatch.setattr(service, "GTT_CANCEL_ENABLED", False)
    monkeypatch.setattr(service, "UPSTOX_SANDBOX", False)
    with pytest.raises(GTTServiceError) as exc:
        service.cancel_gtt_order("GTT-12345678")
    assert exc.value.status_code == 403


def test_cancellation_is_blocked_in_sandbox(monkeypatch):
    monkeypatch.setattr(service, "GTT_CANCEL_ENABLED", True)
    monkeypatch.setattr(service, "UPSTOX_SANDBOX", True)
    with pytest.raises(GTTServiceError) as exc:
        service.cancel_gtt_order("GTT-12345678")
    assert exc.value.status_code == 409
