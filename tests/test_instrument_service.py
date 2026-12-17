from types import SimpleNamespace

import pytest

from services import instrument_service as service


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
    def raise_for_status(self):
        return None
    def json(self):
        return self.payload


class FakeClient:
    payloads = []
    requests = []
    def __init__(self, timeout):
        self.timeout = timeout
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def get(self, url, params):
        self.requests.append((url, params))
        item = self.payloads.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeResponse(item)


def test_fetch_instruments_retries_in_progress_then_returns_completed(monkeypatch):
    FakeClient.payloads = [
        {"status": "in_progress", "processed_count": 2, "instrument_count": 4},
        {"status": "completed", "instruments": [{"trading_symbol": "NIFTY 25000 CE 22 DEC 26"}]},
    ]
    FakeClient.requests = []
    monkeypatch.setattr(service.httpx, "Client", FakeClient)
    sleeps = []
    monkeypatch.setattr(service.time, "sleep", sleeps.append)
    monkeypatch.setattr(service, "INSTRUMENT_API_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(service, "INSTRUMENT_API_RETRY_SECONDS", 7)
    result = service.fetch_nifty_option_instruments()
    assert result["status"] == "completed"
    assert sleeps == [7]
    assert len(FakeClient.requests) == 2
    assert FakeClient.requests[0][1] == {"index": "NIFTY", "type": "options"}


def test_fetch_instruments_times_out_after_bounded_attempts(monkeypatch):
    FakeClient.payloads = [{"status": "in_progress"}] * 2
    monkeypatch.setattr(service.httpx, "Client", FakeClient)
    monkeypatch.setattr(service.time, "sleep", lambda _: None)
    monkeypatch.setattr(service, "INSTRUMENT_API_MAX_ATTEMPTS", 2)
    with pytest.raises(TimeoutError, match="remained in_progress"):
        service.fetch_nifty_option_instruments()


@pytest.mark.parametrize("payload, message", [
    ({"status": "failed"}, "Unexpected instrument API response"),
    ({"status": "completed", "instruments": []}, "returned no instruments"),
    ({"status": "completed", "instruments": None}, "returned no instruments"),
])
def test_fetch_instruments_rejects_invalid_completed_or_status(monkeypatch, payload, message):
    FakeClient.payloads = [payload]
    monkeypatch.setattr(service.httpx, "Client", FakeClient)
    monkeypatch.setattr(service, "INSTRUMENT_API_MAX_ATTEMPTS", 1)
    with pytest.raises(RuntimeError, match=message):
        service.fetch_nifty_option_instruments()


def test_fetch_instruments_propagates_http_client_error(monkeypatch):
    FakeClient.payloads = [RuntimeError("network down")]
    monkeypatch.setattr(service.httpx, "Client", FakeClient)
    with pytest.raises(RuntimeError, match="network down"):
        service.fetch_nifty_option_instruments()
