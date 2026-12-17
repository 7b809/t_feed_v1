import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.market_data import build_market_data_response
from app.config import INDEX_METADATA


class FakeInstrumentStore:
    def get(self, key):
        return {"instrument_key": key, "trading_symbol": INDEX_METADATA[key]["trading_symbol"]}


class FakeSupertrendService:
    intervals = ["1m", "5m"]

    def snapshot(self, key, interval):
        return {"instrument_key": key, "interval": interval, "signals": []}


class FakeXmService:
    def snapshot(self, key):
        return {"instrument": key, "signals": []}


def _request(option_chain_service):
    state = SimpleNamespace(
        instrument_store=FakeInstrumentStore(),
        supertrend_feed_service=FakeSupertrendService(),
        xm_tradeedgepro_service=FakeXmService(),
        nifty_option_chain_service=option_chain_service,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_market_data_response_contains_all_index_indicator_snapshots(monkeypatch):
    today = date(2026, 12, 17)
    monkeypatch.setattr("app.api.market_data._today", lambda: today)
    option_service = SimpleNamespace(active_date=None, selected=[], metadata={})

    response = build_market_data_response(_request(option_service))

    assert response["success"] is True
    assert response["data_scope"] == "today_only"
    assert len(response["indexes"]) == len(INDEX_METADATA)
    nifty = next(item for item in response["indexes"] if item["index"] == "NIFTY")
    assert set(nifty["supertrend"]["intervals"]) == {"1m", "5m"}
    assert nifty["xm_tradeedgepro"]["instrument"] == "NSE_INDEX|Nifty 50"
    assert nifty["option_chain"]["status"] == "not_ready"
    assert {
        "instrument_key": "NSE_INDEX|Nifty 50",
        "trading_symbol": INDEX_METADATA["NSE_INDEX|Nifty 50"]["trading_symbol"],
    } in response["websocket_instruments"]
    banknifty = next(item for item in response["indexes"] if item["index"] == "BANKNIFTY")
    assert banknifty["option_chain"]["status"] == "not_configured"


def test_market_data_response_includes_every_nifty_option_instrument(tmp_path, monkeypatch):
    today = date(2026, 12, 17)
    monkeypatch.setattr("app.api.market_data._today", lambda: today)
    option_a_xm = _write_json(tmp_path / "xm" / "NIFTY_A.json", {
        "instrument": {"instrument_key": "NSE_FO|A", "trading_symbol": "NIFTY_A"},
        "xm_tradeedgepro": {"signals": [{"signal": "buy"}]},
    })
    option_a_st = _write_json(tmp_path / "st" / "NIFTY_A.json", {
        "supertrend": {"1minute": {"signals": [{"signal": "sell"}]}},
    })
    option_b_xm = _write_json(tmp_path / "xm" / "NIFTY_B.json", {
        "instrument": {"instrument_key": "NSE_FO|B", "trading_symbol": "NIFTY_B"},
        "xm_tradeedgepro": {"signals": []},
    })
    option_b_st = _write_json(tmp_path / "st" / "NIFTY_B.json", {
        "supertrend": {"1minute": {"signals": []}},
    })
    option_service = SimpleNamespace(
        active_date=today,
        selected=[
            {"instrument_key": "NSE_FO|A", "trading_symbol": "NIFTY_A"},
            {"instrument_key": "NSE_FO|B", "trading_symbol": "NIFTY_B"},
        ],
        paths={"NSE_FO|A": option_a_xm, "NSE_FO|B": option_b_xm},
        supertrend_paths={"NSE_FO|A": option_a_st, "NSE_FO|B": option_b_st},
        metadata={
            "status": "success",
            "expiry": {"selected_nearest_expiry": "2026-12-24"},
            "files": {"NSE_FO|A": "NIFTY_A.json", "NSE_FO|B": "NIFTY_B.json"},
        },
    )

    response = build_market_data_response(_request(option_service), index="NIFTY")

    assert len(response["indexes"]) == 1
    chain = response["indexes"][0]["option_chain"]
    assert chain["instrument_count"] == 2
    assert chain["ready_count"] == 2
    assert chain["expiry"] == "2026-12-24"
    assert "files" not in chain["metadata"]
    assert chain["websocket_instruments"] == [
        {"instrument_key": "NSE_FO|A", "trading_symbol": "NIFTY_A"},
        {"instrument_key": "NSE_FO|B", "trading_symbol": "NIFTY_B"},
    ]
    assert all(
        set(item) == {"instrument_key", "trading_symbol"}
        for item in chain["websocket_instruments"]
    )
    assert [item["instrument_key"] for item in chain["instruments"]] == [
        "NSE_FO|A", "NSE_FO|B"
    ]
    assert chain["instruments"][0]["xm_tradeedgepro"]["signals"][0]["signal"] == "buy"
    assert chain["instruments"][0]["supertrend"]["1minute"]["signals"][0]["signal"] == "sell"
    assert {"instrument_key": "NSE_FO|A", "trading_symbol": "NIFTY_A"} in response["websocket_instruments"]


def test_market_data_response_accepts_index_alias(monkeypatch):
    monkeypatch.setattr("app.api.market_data._today", lambda: date(2026, 12, 17))
    option_service = SimpleNamespace(active_date=None, selected=[], metadata={})

    response = build_market_data_response(_request(option_service), index="banknifty")

    assert [item["index"] for item in response["indexes"]] == ["BANKNIFTY"]


def test_market_data_response_rejects_unknown_index():
    option_service = SimpleNamespace(active_date=None, selected=[], metadata={})

    with pytest.raises(HTTPException) as exc:
        build_market_data_response(_request(option_service), index="UNKNOWN")

    assert exc.value.status_code == 422
