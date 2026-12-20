from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import tradingview_webhooks as route_module
from api.routes.tradingview_webhooks import router


class StubService:
    def __init__(self, result=None):
        self.result = result or {"status": "processed", "event_type": "exit", "tag_id": "tag-1"}
        self.payload = None

    def ingest(self, payload):
        self.payload = payload
        return self.result


def make_client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_single_endpoint_accepts_all_payload_shapes(monkeypatch):
    stub = StubService()
    monkeypatch.setattr(route_module, "_service", lambda: stub)
    monkeypatch.setattr(route_module, "TRADINGVIEW_WEBHOOK_SECRET", "")
    client = make_client()
    response = client.post("/api/webhooks/tradingview", json={"tagid": "tag-1", "eventid": "e", "target": 1, "exit": True})
    assert response.status_code == 200
    assert stub.payload["exit"] is True


def test_unprocessed_payload_returns_202(monkeypatch):
    stub = StubService({"status": "unprocessed", "reason": "unknown"})
    monkeypatch.setattr(route_module, "_service", lambda: stub)
    monkeypatch.setattr(route_module, "TRADINGVIEW_WEBHOOK_SECRET", "")
    response = make_client().post("/api/webhooks/tradingview", json={"unexpected": True})
    assert response.status_code == 202
    assert response.json()["status"] == "unprocessed"


def test_malformed_json_is_forwarded_to_quarantine_processor(monkeypatch):
    stub = StubService({"status": "unprocessed", "reason": "unsupported"})
    monkeypatch.setattr(route_module, "_service", lambda: stub)
    monkeypatch.setattr(route_module, "TRADINGVIEW_WEBHOOK_SECRET", "")
    response = make_client().post("/api/webhooks/tradingview", content="{not-json", headers={"content-type": "application/json"})
    assert response.status_code == 202
    assert "_malformed_json" in stub.payload


def test_shared_secret_can_be_supplied_as_tradingview_url_query_parameter(monkeypatch):
    stub = StubService()
    monkeypatch.setattr(route_module, "_service", lambda: stub)
    monkeypatch.setattr(route_module, "TRADINGVIEW_WEBHOOK_SECRET", "top-secret")
    client = make_client()
    denied = client.post("/api/webhooks/tradingview", json={})
    allowed = client.post("/api/webhooks/tradingview?secret=top-secret", json={})
    assert denied.status_code == 401
    assert allowed.status_code == 200
