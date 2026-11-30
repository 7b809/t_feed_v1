import asyncio

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api.external_routes import index_signals as external_routes
from api.routes import index_signals as internal_routes
from core import index_signal_auth
from models.index_signal_models import IndexSignalRequest


def test_internal_and_external_supertrend_routes_call_the_shared_service(monkeypatch):
    calls = []
    expected = {"status": "SUCCESS", "contracts": {"CE": {}, "PE": {}}}

    def fake_service(underlying_key, *, expiry=None):
        calls.append((underlying_key, expiry))
        return expected

    monkeypatch.setattr(internal_routes, "get_index_ce_pe_supertrend", fake_service)
    monkeypatch.setattr(external_routes, "get_index_ce_pe_supertrend", fake_service)
    body = IndexSignalRequest(underlying_key="NIFTY")
    assert internal_routes.internal_index_supertrend(body) == expected
    assert external_routes.external_index_supertrend(body) == expected
    assert calls == [("NIFTY", None), ("NIFTY", None)]


def test_external_index_auth_requires_matching_x_api_key_header(monkeypatch):
    key = "k" * 32
    monkeypatch.setattr(index_signal_auth, "EXTERNAL_API_SOURCE_TOKEN", key)
    asyncio.run(index_signal_auth.require_index_signal_api_key(key))
    with pytest.raises(HTTPException) as missing:
        asyncio.run(index_signal_auth.require_index_signal_api_key(None))
    assert missing.value.status_code == 401
    with pytest.raises(HTTPException) as incorrect:
        asyncio.run(index_signal_auth.require_index_signal_api_key("x" * 32))
    assert incorrect.value.status_code == 401


def test_external_index_auth_fails_closed_when_key_is_not_configured(monkeypatch):
    monkeypatch.setattr(index_signal_auth, "EXTERNAL_API_SOURCE_TOKEN", "")
    with pytest.raises(HTTPException) as error:
        asyncio.run(index_signal_auth.require_index_signal_api_key("k" * 40))
    assert error.value.status_code == 503


def test_external_index_request_does_not_accept_api_token_in_json():
    with pytest.raises(ValidationError):
        IndexSignalRequest(underlying_key="NIFTY", api_token="must-be-in-header")



def test_supertrend_routes_accept_an_omitted_body_and_use_nifty_auto_expiry(monkeypatch):
    calls = []
    expected = {"status": "SUCCESS", "contracts": {"CE": {}, "PE": {}}}

    def fake_service(underlying_key, *, expiry=None):
        calls.append((underlying_key, expiry))
        return expected

    monkeypatch.setattr(internal_routes, "get_index_ce_pe_supertrend", fake_service)
    monkeypatch.setattr(external_routes, "get_index_ce_pe_supertrend", fake_service)

    assert internal_routes.internal_index_supertrend() == expected
    assert external_routes.external_index_supertrend() == expected
    assert calls == [
        ("NSE_INDEX|Nifty 50", None),
        ("NSE_INDEX|Nifty 50", None),
    ]


def test_supertrend_routes_accept_empty_json_model_and_preserve_explicit_expiry(monkeypatch):
    calls = []

    def fake_service(underlying_key, *, expiry=None):
        calls.append((underlying_key, expiry))
        return {"status": "SUCCESS"}

    monkeypatch.setattr(internal_routes, "get_index_ce_pe_supertrend", fake_service)
    result = internal_routes.internal_index_supertrend(IndexSignalRequest(
        underlying_key="BANKNIFTY",
        expiry="2026-12-03",
    ))

    assert result == {"status": "SUCCESS"}
    assert calls == [("BANKNIFTY", "2026-12-03")]
