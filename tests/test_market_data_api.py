import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from app.api.market_data import market_data_websocket_instruments
from app.config import INDEX_METADATA, settings


def _request(*, option_service=None, index_ready=True):
    keys = list(INDEX_METADATA)
    supertrend_runtime = {
        (key, "1m"): {"meta": INDEX_METADATA[key]} for key in keys
    } if index_ready else {}
    xm_runtime = {
        key: {"meta": INDEX_METADATA[key]} for key in keys
    } if index_ready else {}
    state = SimpleNamespace(
        supertrend_feed_service=SimpleNamespace(_runtime=supertrend_runtime),
        xm_tradeedgepro_service=SimpleNamespace(_runtime=xm_runtime),
        nifty_option_chain_service=option_service,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_index_type_without_index_returns_all_ready_indexes():
    response = market_data_websocket_instruments(_request(), type="index")

    expected = [
        {
            "instrument_key": key,
            "trading_symbol": metadata["trading_symbol"],
        }
        for key, metadata in INDEX_METADATA.items()
    ]
    assert response["success"] is True
    assert response["type"] == "index"
    assert response["instrument_count"] == len(expected)
    assert response["instruments"] == expected


def test_index_type_with_index_returns_only_requested_index():
    response = market_data_websocket_instruments(
        _request(), index="nifty", type="index"
    )

    assert response["index"] == "NIFTY"
    assert response["instruments"] == [{
        "instrument_key": "NSE_INDEX|Nifty 50",
        "trading_symbol": "NIFTY",
    }]


def test_index_type_returns_all_configured_indexes_even_before_runtime_initialization():
    response = market_data_websocket_instruments(
        _request(index_ready=False), type="index"
    )

    assert response["instrument_count"] == len(INDEX_METADATA)
    assert {
        item["instrument_key"] for item in response["instruments"]
    } == set(INDEX_METADATA)


def test_options_type_returns_only_contracts_with_both_indicator_files(tmp_path):
    today = datetime.now(ZoneInfo(settings.market_timezone)).date()
    ready_xm = _write_json(tmp_path / "xm" / "NIFTY_A.json", {
        "xm_tradeedgepro": {"signals": []},
    })
    ready_st = _write_json(tmp_path / "st" / "NIFTY_A.json", {
        "supertrend": {"1minute": {"signals": []}},
    })
    missing_st = tmp_path / "st" / "NIFTY_B.json"
    option_service = SimpleNamespace(
        active_date=today,
        selected=[
            {"instrument_key": "NSE_FO|58484", "trading_symbol": "NIFTY 24550 CE 22 DEC 26"},
            {"instrument_key": "NSE_FO|58486", "trading_symbol": "NIFTY 24600 CE 22 DEC 26"},
        ],
        paths={"NSE_FO|58484": ready_xm, "NSE_FO|58486": ready_xm},
        supertrend_paths={"NSE_FO|58484": ready_st, "NSE_FO|58486": missing_st},
    )

    response = market_data_websocket_instruments(
        _request(option_service=option_service), index="NIFTY", type="options"
    )

    assert response["index"] == "NIFTY"
    assert response["type"] == "options"
    assert response["status"] == "in_progress"
    assert response["instrument_count"] == 2
    assert response["processed_count"] == 1
    assert response["failed_count"] == 0
    assert response["instruments"] == [{
        "instrument_key": "NSE_FO|58484",
        "trading_symbol": "NIFTY 24550 CE 22 DEC 26",
    }]


def test_options_type_reports_completed_when_all_selected_instruments_are_ready(tmp_path):
    today = datetime.now(ZoneInfo(settings.market_timezone)).date()
    xm_a = _write_json(tmp_path / "xm" / "A.json", {"xm_tradeedgepro": {"signals": []}})
    xm_b = _write_json(tmp_path / "xm" / "B.json", {"xm_tradeedgepro": {"signals": []}})
    st_a = _write_json(tmp_path / "st" / "A.json", {"supertrend": {"1minute": {"signals": []}}})
    st_b = _write_json(tmp_path / "st" / "B.json", {"supertrend": {"1minute": {"signals": []}}})
    selected = [
        {"instrument_key": "NSE_FO|A", "trading_symbol": "NIFTY A"},
        {"instrument_key": "NSE_FO|B", "trading_symbol": "NIFTY B"},
    ]
    option_service = SimpleNamespace(
        active_date=today,
        selected=selected,
        paths={"NSE_FO|A": xm_a, "NSE_FO|B": xm_b},
        supertrend_paths={"NSE_FO|A": st_a, "NSE_FO|B": st_b},
        metadata={"status": "success", "instrument_summary": {"processed": 2, "failed": 0}},
        last_run={"status": "success"},
    )

    response = market_data_websocket_instruments(
        _request(option_service=option_service), index="NIFTY", type="options"
    )

    assert response["status"] == "completed"
    assert response["instrument_count"] == 2
    assert response["processed_count"] == 2
    assert response["failed_count"] == 0
    assert len(response["instruments"]) == 2


def test_options_type_requires_index():
    with pytest.raises(HTTPException) as exc:
        market_data_websocket_instruments(_request(), type="options")
    assert exc.value.status_code == 422


def test_options_type_returns_empty_for_index_without_scheduled_option_chain():
    response = market_data_websocket_instruments(
        _request(), index="SENSEX", type="options"
    )

    assert response["index"] == "SENSEX"
    assert response["instrument_count"] == 0
    assert response["instruments"] == []


def test_rejects_unsupported_index():
    with pytest.raises(HTTPException) as exc:
        market_data_websocket_instruments(_request(), index="UNKNOWN", type="index")
    assert exc.value.status_code == 422


def test_rejects_unsupported_type():
    with pytest.raises(HTTPException) as exc:
        market_data_websocket_instruments(_request(), index="NIFTY", type="all")
    assert exc.value.status_code == 422


def test_latest_market_data_api_is_removed():
    from app.api.market_data import router

    paths = {route.path for route in router.routes}
    assert "/api/v1/market-data/latest" not in paths
    assert "/api/v1/market-data/websocket-instruments" in paths
