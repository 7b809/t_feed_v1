"""Tests for compact and verbose regular order placement responses."""

from models.order_models import PlaceOrderRequest
from services.order_service import _compact_place_order_response


def test_verbose_defaults_to_false_and_can_be_enabled():
    base = {"instrument_token": "NSE_FO|42760"}
    assert PlaceOrderRequest(**base).verbose is False
    assert PlaceOrderRequest(**base, verbose=True).verbose is True


def test_compact_response_separates_accepted_placement_from_rejected_execution():
    full_result = {
        "status": "rejected",
        "order_ids": ["261208000417468"],
        "order_details": [
            {
                "status": "FETCHED",
                "order_id": "261208000417468",
                "response": {
                    "status": "success",
                    "data": {
                        "order_id": "261208000417468",
                        "status": "rejected",
                        "instrument_token": "NSE_FO|42760",
                        "trading_symbol": "NIFTY26D0825950CE",
                        "transaction_type": "BUY",
                        "quantity": 130,
                        "average_price": 0.0,
                        "filled_quantity": 0,
                        "pending_quantity": 0,
                        "status_message": "You need to add Rs. 8846.50 in your account to place this trade.",
                    },
                },
            }
        ],
        "quantity_mode": "LOTS",
        "requested_lots": 2,
        "resolved_lot_size": 65,
        "quantity": 130,
        "sandbox": False,
        "persistence": {"local_saved": True, "mongo_saved": True},
    }

    compact = _compact_place_order_response(full_result)

    assert compact["status"] == "placed"
    assert compact["placement_status"] == "ACCEPTED"
    assert compact["execution_status"] == "REJECTED"
    assert compact["order_ids"] == ["261208000417468"]
    assert compact["order_details"] == [
        {
            "order_id": "261208000417468",
            "status": "rejected",
            "instrument_token": "NSE_FO|42760",
            "trading_symbol": "NIFTY26D0825950CE",
            "transaction_type": "BUY",
            "quantity": 130,
            "average_price": 0.0,
            "filled_quantity": 0,
            "pending_quantity": 0,
            "rejection_reason": "You need to add Rs. 8846.50 in your account to place this trade.",
        }
    ]
    assert compact["quantity_mode"] == "LOTS"
    assert compact["requested_lots"] == 2
    assert compact["resolved_lot_size"] == 65
    assert compact["quantity"] == 130
    assert compact["sandbox"] is False
    assert compact["persistence"] == {"local_saved": True, "mongo_saved": True}
    # Compact output must not expose the full event/audit or raw broker envelope.
    assert "order" not in compact
    assert "broker_response" not in compact
    assert "order_details_status" not in compact


def test_compact_response_reports_open_and_filled_execution_states():
    open_result = {
        "order_ids": ["open-id"],
        "order_details": [
            {
                "status": "FETCHED",
                "order_id": "open-id",
                "response": {
                    "data": {
                        "order_id": "open-id",
                        "status": "open",
                        "quantity": 65,
                        "filled_quantity": 0,
                        "pending_quantity": 65,
                    }
                },
            }
        ],
    }
    filled_result = {
        "order_ids": ["filled-id"],
        "order_details": [
            {
                "status": "FETCHED",
                "order_id": "filled-id",
                "response": {
                    "data": {
                        "order_id": "filled-id",
                        "status": "complete",
                        "quantity": 65,
                        "filled_quantity": 65,
                        "pending_quantity": 0,
                    }
                },
            }
        ],
    }

    assert _compact_place_order_response(open_result)["execution_status"] == "OPEN"
    assert _compact_place_order_response(filled_result)["execution_status"] == "FILLED"


def test_compact_response_accepts_flattened_order_detail_records():
    result = {
        "order_ids": ["flat-id"],
        "order_details": [
            {
                "order_id": "flat-id",
                "status": "rejected",
                "instrument_token": "NSE_FO|42760",
                "trading_symbol": "NIFTY26D0825950CE",
                "transaction_type": "BUY",
                "quantity": 130,
                "average_price": 0.0,
                "filled_quantity": 0,
                "pending_quantity": 0,
                "status_message": "Insufficient funds",
            }
        ],
    }

    compact = _compact_place_order_response(result)

    assert compact["execution_status"] == "REJECTED"
    assert compact["order_details"][0]["rejection_reason"] == "Insufficient funds"


def test_compact_response_uses_unknown_when_details_cannot_be_fetched():
    result = {
        "order_ids": ["not-fetched"],
        "order_details": [
            {
                "status": "FETCH_FAILED",
                "order_id": "not-fetched",
                "error": "Upstox details unavailable",
            }
        ],
    }

    compact = _compact_place_order_response(result)

    assert compact["placement_status"] == "ACCEPTED"
    assert compact["execution_status"] == "UNKNOWN"
    assert compact["order_details"][0]["status"] == "unknown"
