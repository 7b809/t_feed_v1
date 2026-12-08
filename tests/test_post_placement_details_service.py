from services import post_placement_details_service as details_service


class _SDKResponse:
    def to_dict(self):
        return {
            "status": "success",
            "data": {"status": "complete", "filled_quantity": 65},
        }


def test_fetch_order_details_uses_order_api_and_preserves_raw_response(monkeypatch):
    calls = {}

    class FakeOrderApi:
        def __init__(self, client):
            calls["client"] = client

        def get_order_status(self, *, order_id):
            calls["order_id"] = order_id
            return _SDKResponse()

    monkeypatch.setattr(details_service, "_new_client", lambda: "client")
    monkeypatch.setattr(details_service.upstox_client, "OrderApi", FakeOrderApi)

    result = details_service.fetch_order_details("ORDER-123")

    assert result["status"] == "FETCHED"
    assert result["order_id"] == "ORDER-123"
    assert result["response"]["data"]["status"] == "complete"
    assert calls["order_id"] == "ORDER-123"


def test_fetch_gtt_order_details_uses_order_api_v3(monkeypatch):
    calls = {}

    class FakeOrderApiV3:
        def __init__(self, client):
            calls["client"] = client

        def get_gtt_order_details(self, *, gtt_order_id):
            calls["gtt_order_id"] = gtt_order_id
            return _SDKResponse()

    monkeypatch.setattr(details_service, "_new_client", lambda: "client")
    monkeypatch.setattr(details_service.upstox_client, "OrderApiV3", FakeOrderApiV3)

    result = details_service.fetch_gtt_order_details("GTT-C123")

    assert result["status"] == "FETCHED"
    assert result["gtt_order_id"] == "GTT-C123"
    assert result["response"]["data"]["status"] == "complete"
    assert calls["gtt_order_id"] == "GTT-C123"


def test_invalid_gtt_id_does_not_call_sdk():
    result = details_service.fetch_gtt_order_details("not-a-gtt-id")

    assert result["status"] == "FETCH_FAILED"
    assert result["gtt_order_id"] == "not-a-gtt-id"
