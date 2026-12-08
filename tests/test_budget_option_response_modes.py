"""Compact and verbose response-mode tests for budget-based option orders."""

from api.external_routes.options import BudgetOptionOrdersRequest
from sandbox_services import budget_option_order_service as service


def _contract(key, strike, ltp):
    return {
        "instrument_key": key,
        "instrument_type": "CE",
        "trading_symbol": f"NIFTY {strike} CE 08 DEC 26",
        "expiry": "2026-12-08",
        "strike_price": strike,
        "moneyness": "ATM",
        "strike_offset": 0,
        "market_data": {"ltp": ltp, "volume": 1000, "oi": 2000},
        "lot_size": 65,
    }


def _chain():
    return {
        "status": "SUCCESS",
        "underlying_key": "NSE_INDEX|Nifty 50",
        "underlying_symbol": "NIFTY",
        "underlying_ltp": 25997.5,
        "expiry_keyword": "current_week",
        "expiry_used": "2026-12-08",
        "ce_contracts": [_contract("NSE_FO|42758", 25900, 113.65)],
        "pe_contracts": [],
    }


def _place_result(status="rejected"):
    return {
        "status": "SUCCESS",
        "context": {
            "order_ids": ["261208000438680"],
            "lot_size": 65,
            "quantity": 130,
            "order_details": [
                {
                    "status": "FETCHED",
                    "order_id": "261208000438680",
                    "response": {
                        "status": "success",
                        "data": {
                            "order_id": "261208000438680",
                            "status": status,
                            "instrument_token": "NSE_FO|42758",
                            "trading_symbol": "NIFTY26D0825900CE",
                            "transaction_type": "BUY",
                            "quantity": 130,
                            "average_price": 0,
                            "filled_quantity": 0 if status == "rejected" else 130,
                            "pending_quantity": 0,
                            "status_message": "Insufficient funds" if status == "rejected" else None,
                        },
                    },
                }
            ],
        },
        "response": {"status": "success", "data": {"order_ids": ["261208000438680"]}},
    }


def _run(monkeypatch, *, verbose=False, execute=True, budget_min=100, budget_max=150):
    monkeypatch.setattr(service, "get_nearest_expiry_option_contracts", lambda **kwargs: _chain())
    monkeypatch.setattr(service, "assert_new_entries_allowed", lambda: {"new_entries_allowed": True})
    monkeypatch.setattr(service, "place_order_service", lambda **kwargs: _place_result())
    return service.place_option_orders_by_budget(
        underlying_key="NSE_INDEX|Nifty 50",
        budget_min=budget_min,
        budget_max=budget_max,
        option_type="CE",
        execute=execute,
        lot=2,
        verbose=verbose,
    )


def test_request_verbose_defaults_false_and_can_be_enabled():
    base = {"budget_min": 100, "budget_max": 150, "option_type": "CE"}
    assert BudgetOptionOrdersRequest(**base).verbose is False
    assert BudgetOptionOrdersRequest(**base, verbose=True).verbose is True


def test_default_compact_response_keeps_selected_instrument_and_compact_order(monkeypatch):
    result = _run(monkeypatch)

    assert result["status"] == "SUCCESS"
    assert "matching_contracts" not in result
    assert "selected_contracts" not in result
    assert result["matching_contracts_count"] == 1
    assert result["selected_contracts_count"] == 1
    assert result["selected_instrument"]["instrument_key"] == "NSE_FO|42758"
    assert result["selected_instruments"][0]["trading_symbol"] == "NIFTY 25900 CE 08 DEC 26"

    placement = result["placement_results"][0]
    assert placement["placement_status"] == "ACCEPTED"
    assert placement["execution_status"] == "REJECTED"
    assert placement["order_response"]["placement_status"] == "ACCEPTED"
    assert placement["order_response"]["execution_status"] == "REJECTED"
    assert placement["order_response"]["order_ids"] == ["261208000438680"]
    assert placement["order_response"]["order_details"][0]["rejection_reason"] == "Insufficient funds"
    assert "context" not in placement["order_response"]
    assert "response" not in placement["order_response"]


def test_compact_response_maps_top_level_place_order_service_result(monkeypatch):
    monkeypatch.setattr(service, "get_nearest_expiry_option_contracts", lambda **kwargs: _chain())
    monkeypatch.setattr(service, "assert_new_entries_allowed", lambda: {"new_entries_allowed": True})
    monkeypatch.setattr(
        service,
        "place_order_service",
        lambda **kwargs: {
            "status": "SUCCESS",
            "instrument_token": "NSE_FO|42758",
            "lot_size": 65,
            "quantity": 130,
            "order_ids": ["261208000467194"],
            "order_details": [
                {
                    "status": "FETCHED",
                    "order_id": "261208000467194",
                    "response": {
                        "status": "success",
                        "data": {
                            "order_id": "261208000467194",
                            "status": "open",
                            "instrument_token": "NSE_FO|42758",
                            "quantity": 130,
                            "filled_quantity": 0,
                            "pending_quantity": 130,
                        },
                    },
                }
            ],
            "response": {
                "status": "success",
                "data": {"order_ids": ["261208000467194"]},
            },
        },
    )

    result = service.place_option_orders_by_budget(
        underlying_key="NSE_INDEX|Nifty 50",
        budget_min=100,
        budget_max=150,
        option_type="CE",
        execute=True,
        lot=2,
    )

    order = result["placement_results"][0]["order_response"]
    assert order["placement_status"] == "ACCEPTED"
    assert order["execution_status"] == "OPEN"
    assert order["order_ids"] == ["261208000467194"]
    assert order["resolved_lot_size"] == 65
    assert order["quantity"] == 130
    assert order["order_details"][0]["order_id"] == "261208000467194"
    assert order["order_details"][0]["pending_quantity"] == 130


def test_verbose_true_preserves_full_legacy_response(monkeypatch):
    result = _run(monkeypatch, verbose=True)

    assert "matching_contracts" in result
    assert "selected_contracts" in result
    assert "selected_instrument" in result
    assert result["placement_results"][0]["order_response"]["context"]["quantity"] == 130
    assert result["placement_results"][0]["order_response"]["response"]["data"]["order_ids"] == [
        "261208000438680"
    ]


def test_no_matches_supports_both_response_modes(monkeypatch):
    compact = _run(monkeypatch, budget_min=200, budget_max=210)
    verbose = _run(monkeypatch, verbose=True, budget_min=200, budget_max=210)

    assert compact["status"] == "NO_MATCHES"
    assert "matching_contracts" not in compact
    assert "selected_contracts" not in compact
    assert compact["selected_instruments"] == []
    assert compact["placement_results"] == []

    assert verbose["status"] == "NO_MATCHES"
    assert verbose["matching_contracts"] == []
    assert verbose["selected_contracts"] == []


def test_preview_compact_response_does_not_submit_orders(monkeypatch):
    monkeypatch.setattr(service, "get_nearest_expiry_option_contracts", lambda **kwargs: _chain())
    monkeypatch.setattr(
        service,
        "place_order_service",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("preview must not place orders")),
    )
    result = service.place_option_orders_by_budget(
        budget_min=100,
        budget_max=150,
        option_type="CE",
        execute=False,
    )

    assert result["status"] == "PREVIEW"
    assert result["selected_instrument"]["instrument_key"] == "NSE_FO|42758"
    assert "matching_contracts" not in result
    assert result["placement_results"] == []
