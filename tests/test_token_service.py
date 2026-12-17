from types import SimpleNamespace

import pytest

from core import token_service


def test_fetch_access_token_returns_trimmed_token(monkeypatch):
    monkeypatch.setattr(token_service, "get_mongo_db", lambda: {
        "app_tokens": SimpleNamespace(find_one=lambda query: {"access_token": "  secret-token  "})
    })
    assert token_service.fetch_access_token() == "secret-token"


@pytest.mark.parametrize("document", [None, {}, {"access_token": ""}, {"access_token": None}, {"access_token": 123}])
def test_fetch_access_token_rejects_missing_or_invalid_token(monkeypatch, document):
    monkeypatch.setattr(token_service, "get_mongo_db", lambda: {
        "app_tokens": SimpleNamespace(find_one=lambda query: document)
    })
    with pytest.raises(RuntimeError, match="Missing access_token"):
        token_service.fetch_access_token()


def test_validate_access_token_rejects_blank_token():
    assert token_service.validate_access_token("  ") is False


def test_validate_access_token_closes_client(monkeypatch):
    calls = {}
    class Client:
        def close(self):
            calls["closed"] = True
    class UserApi:
        def __init__(self, client):
            calls["client"] = client
        def get_profile(self, version):
            calls["version"] = version
    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=lambda config: Client(),
        UserApi=UserApi,
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)
    assert token_service.validate_access_token("token") is True
    assert calls["closed"] is True


def test_validate_access_token_returns_false_on_sdk_error(monkeypatch):
    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=lambda config: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)
    assert token_service.validate_access_token("token") is False
