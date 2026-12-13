import pytest
from pydantic import ValidationError

from api.external_routes.options import BudgetOptionOrdersRequest
from sandbox_services import budget_option_order_service as budget_service


def _contract(strike, side, ltp):
    return {
        "instrument_key": f"NSE_FO|{side}|{strike}",
        "instrument_type": side,
        "strike_price": strike,
        "strike_offset": strike - 26125,
        "expiry": "2026-12-17",
        "market_data": {"ltp": ltp, "volume": 100, "oi": 200},
        "metadata": {
            "trading_symbol": f"NIFTY {strike} {side}",
            "lot_size": 65,
            "exchange": "NFO",
        },
    }


def _chain(ce_contracts=None, pe_contracts=None, underlying_ltp=26125):
    return {
        "status": "SUCCESS",
        "underlying_key": "NSE_INDEX|Nifty 50",
        "underlying_symbol": "NIFTY",
        "underlying_ltp": underlying_ltp,
        "expiry_keyword": "current_week",
        "expiry_used": "2026-12-17",
        "ce_contracts": ce_contracts or [],
        "pe_contracts": pe_contracts or [],
    }


def test_atm_rounding_uses_strike_interval_and_half_up_midpoint():
    contracts = [
        _contract(26050, "CE", 50),
        _contract(26100, "CE", 55),
        _contract(26150, "CE", 60),
        _contract(26200, "CE", 65),
    ]

    strike, interval = budget_service._round_to_strike_interval(26125, contracts)

    assert interval == 50
    assert strike == 26150


def test_atm_rounding_supports_non_50_point_intervals():
    contracts = [
        _contract(26000, "CE", 50),
        _contract(26025, "CE", 55),
        _contract(26050, "CE", 60),
    ]

    strike, interval = budget_service._round_to_strike_interval(26038, contracts)

    assert interval == 25
    assert strike == 26050


def test_budget_request_defaults_atm_flag_to_false():
    request = BudgetOptionOrdersRequest(
        budget_min=60,
        budget_max=70,
        option_type="CE",
    )

    assert request.use_atm_strike is False


def test_atm_request_ignores_inverted_budget_values():
    request = BudgetOptionOrdersRequest(
        budget_min=100,
        budget_max=10,
        option_type="CE",
        use_atm_strike=True,
    )

    assert request.use_atm_strike is True


def test_budget_request_still_rejects_inverted_range_when_atm_is_false():
    with pytest.raises(ValidationError):
        BudgetOptionOrdersRequest(
            budget_min=100,
            budget_max=10,
            option_type="CE",
            use_atm_strike=False,
        )


@pytest.mark.parametrize("side", ["CE", "PE"])
def test_atm_mode_selects_rounded_underlying_strike_and_ignores_budget(monkeypatch, side):
    contracts = [
        _contract(26100, side, 15),
        _contract(26150, side, 120),
    ]
    monkeypatch.setattr(
        budget_service,
        "get_nearest_expiry_option_contracts",
        lambda **kwargs: _chain(
            ce_contracts=contracts if side == "CE" else [],
            pe_contracts=contracts if side == "PE" else [],
        ),
    )

    result = budget_service.place_option_orders_by_budget(
        budget_min=999,
        budget_max=1,
        option_type=side,
        use_atm_strike=True,
        execute=False,
        verbose=True,
    )

    assert result["status"] == "PREVIEW"
    assert result["selection_mode"] == "ATM_STRIKE"
    assert result["atm_selection"]["underlying_ltp"] == 26125
    assert result["atm_selection"]["strike_interval"] == 50
    assert result["atm_selection"]["rounded_strike"] == 26150
    assert result["budget_range"]["ignored"] is True
    assert result["selected_contracts_count"] == 1
    assert result["selected_contracts"][0]["strike_price"] == 26150
    assert result["selected_contracts"][0]["ltp"] == 120


def test_atm_mode_returns_no_matches_if_rounded_strike_is_unavailable(monkeypatch):
    contracts = [
        _contract(26000, "CE", 50),
        _contract(26100, "CE", 55),
        _contract(26300, "CE", 60),
    ]
    monkeypatch.setattr(
        budget_service,
        "get_nearest_expiry_option_contracts",
        lambda **kwargs: _chain(ce_contracts=contracts, underlying_ltp=26150),
    )

    result = budget_service.place_option_orders_by_budget(
        budget_min=1,
        budget_max=2,
        option_type="CE",
        use_atm_strike=True,
        execute=False,
        verbose=True,
    )

    assert result["status"] == "NO_MATCHES"
    assert result["atm_selection"]["rounded_strike"] == 26200
    assert result["selected_contracts_count"] == 0


def test_default_budget_mode_preserves_premium_filtering(monkeypatch):
    contracts = [
        _contract(26100, "CE", 65),
        _contract(26150, "CE", 120),
    ]
    monkeypatch.setattr(
        budget_service,
        "get_nearest_expiry_option_contracts",
        lambda **kwargs: _chain(ce_contracts=contracts),
    )

    result = budget_service.place_option_orders_by_budget(
        budget_min=60,
        budget_max=70,
        option_type="CE",
        execute=False,
        verbose=True,
    )

    assert result["selection_mode"] == "BUDGET"
    assert result["matching_contracts_count"] == 1
    assert result["selected_contracts"][0]["strike_price"] == 26100



def test_atm_execute_uses_existing_order_placement_path(monkeypatch):
    contracts = [
        _contract(26100, "CE", 15),
        _contract(26150, "CE", 120),
    ]
    placed = {}
    monkeypatch.setattr(
        budget_service,
        "get_nearest_expiry_option_contracts",
        lambda **kwargs: _chain(ce_contracts=contracts),
    )
    monkeypatch.setattr(budget_service, "assert_new_entries_allowed", lambda: None)

    def fake_place_order(**kwargs):
        placed.update(kwargs)
        return {"status": "SUCCESS", "response": {"data": {"order_id": "TEST-ORDER"}}}

    monkeypatch.setattr(budget_service, "place_order_service", fake_place_order)

    result = budget_service.place_option_orders_by_budget(
        budget_min=999,
        budget_max=1,
        option_type="CE",
        use_atm_strike=True,
        execute=True,
        verbose=True,
    )

    assert result["status"] == "SUCCESS"
    assert placed["instrument_token"] == "NSE_FO|CE|26150"
    assert result["placement_results"][0]["status"] == "SUCCESS"



def test_options_route_forwards_atm_flag(monkeypatch):
    from api.external_routes import options as options_routes

    captured = {}

    def fake_budget_service(**kwargs):
        captured.update(kwargs)
        return {"status": "PREVIEW", "selected_contracts": []}

    monkeypatch.setattr(
        options_routes,
        "place_option_orders_by_budget",
        fake_budget_service,
    )
    body = BudgetOptionOrdersRequest(
        budget_min=60,
        budget_max=70,
        option_type="PE",
        use_atm_strike=True,
    )

    result = options_routes.external_place_option_orders_by_budget(body)

    assert result["status"] == "PREVIEW"
    assert captured["use_atm_strike"] is True
