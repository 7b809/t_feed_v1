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


def test_validate_access_token_succeeds_with_sdk_client_without_close(monkeypatch):
    """Match the real SDK interface: ApiClient has no public close() method."""
    calls = {}

    class ApiClient:
        # Intentionally no close() method.
        def __init__(self, configuration):
            calls["configuration"] = configuration

    class UserApi:
        def __init__(self, client):
            calls["client"] = client

        def get_profile(self, version):
            calls["version"] = version
            return object()

    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=ApiClient,
        UserApi=UserApi,
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)

    assert token_service.validate_access_token(" token ") is True
    assert calls["configuration"].access_token == "token"
    assert calls["version"] == token_service.UPSTOX_API_VERSION
    assert isinstance(calls["client"], ApiClient)


def test_validate_access_token_returns_false_on_sdk_error(monkeypatch):
    class ApiClient:
        def __init__(self, configuration):
            pass

    class UserApi:
        def __init__(self, client):
            pass

        def get_profile(self, version):
            raise RuntimeError("profile request failed")

    sdk = SimpleNamespace(
        Configuration=lambda: SimpleNamespace(access_token=None),
        ApiClient=ApiClient,
        UserApi=UserApi,
    )
    monkeypatch.setitem(__import__("sys").modules, "upstox_client", sdk)
    assert token_service.validate_access_token("token") is False
