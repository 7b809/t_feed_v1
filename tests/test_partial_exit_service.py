from __future__ import annotations

import pytest

from models.order_models import PartialExitRequest
from services.partial_exit_service import (
    PartialExitError,
    _find_position,
    _get_original_order,
    _pending_exit_quantity,
)


class FakeOrderApi:
    def __init__(self, order=None, book=None):
        self.order = order or {}
        self.book = book or {}

    def get_order_status(self, order_id):
        return self.order

    def get_order_book(self, api_version):
        assert api_version == "2.0"
        return self.book


def test_partial_exit_request_requires_order_id_and_positive_lots():
    request = PartialExitRequest(order_id="UPSTOX-123", lots_to_exit=1)
    assert request.order_id == "UPSTOX-123"
    assert request.lots_to_exit == 1

    with pytest.raises(Exception):
        PartialExitRequest(order_id="UPSTOX-123", lots_to_exit=0)


def test_partial_exit_request_uses_order_id_and_ignores_tag_lookup():
    request = PartialExitRequest(
        order_id="UPSTOX-123",
        lots_to_exit=1,
        tag="strategy-tag",
    )
    assert request.order_id == "UPSTOX-123"
    assert "tag" not in request.model_dump()


def test_find_position_matches_instrument_and_product():
    rows = [
        {
            "instrument_token": "NSE_FO|12345",
            "product": "I",
            "quantity": 130,
        },
        {
            "instrument_token": "NSE_FO|12345",
            "product": "D",
            "quantity": 65,
        },
    ]
    result = _find_position(rows, "NSE_FO|12345", "D")
    assert result["quantity"] == 65


def test_find_position_rejects_missing_or_ambiguous_position():
    with pytest.raises(PartialExitError):
        _find_position([], "NSE_FO|12345", "I")

    with pytest.raises(PartialExitError):
        _find_position(
            [
                {"instrument_token": "NSE_FO|12345", "product": "I", "quantity": 65},
                {"instrument_token": "NSE_FO|12345", "product": "I", "quantity": 130},
            ],
            "NSE_FO|12345",
            "I",
        )


def test_original_order_must_be_filled_and_have_no_pending_quantity():
    api = FakeOrderApi(
        order={
            "data": {
                "instrument_token": "NSE_FO|12345",
                "product": "I",
                "status": "complete",
                "filled_quantity": 130,
                "pending_quantity": 0,
            }
        }
    )
    assert _get_original_order(api, "UPSTOX-123")["filled_quantity"] == 130

    api.order = {
        "data": {
            "instrument_token": "NSE_FO|12345",
            "product": "I",
            "status": "open",
            "filled_quantity": 65,
            "pending_quantity": 65,
        }
    }
    with pytest.raises(PartialExitError):
        _get_original_order(api, "UPSTOX-123")


def test_pending_opposite_side_orders_are_reserved():
    api = FakeOrderApi(
        book={
            "status": "success",
            "data": [
                {
                    "instrument_token": "NSE_FO|12345",
                    "product": "I",
                    "transaction_type": "SELL",
                    "status": "open",
                    "quantity": 130,
                    "filled_quantity": 65,
                    "pending_quantity": 65,
                },
                {
                    "instrument_token": "NSE_FO|12345",
                    "product": "I",
                    "transaction_type": "SELL",
                    "status": "complete",
                    "quantity": 65,
                    "filled_quantity": 65,
                    "pending_quantity": 0,
                },
                {
                    "instrument_token": "NSE_FO|99999",
                    "product": "I",
                    "transaction_type": "SELL",
                    "status": "open",
                    "quantity": 65,
                    "filled_quantity": 0,
                    "pending_quantity": 65,
                },
            ],
        }
    )
    assert _pending_exit_quantity(api, "NSE_FO|12345", "I", "SELL") == 65
