from api.external_routes._common import sanitize_external_payload


def test_regular_order_details_are_flattened_and_private_fields_removed():
    payload = {
        "status": "placed",
        "order_ids": ["261208000213163"],
        "order_details_status": "FETCHED",
        "order_details": [
            {
                "status": "FETCHED",
                "order_id": "261208000213163",
                "response": {
                    "status": "success",
                    "data": {
                        "exchange": "NFO",
                        "product": "I",
                        "price": 178.5,
                        "quantity": 65,
                        "status": "rejected",
                        "placed_by": "7AAHPJ",
                        "trading_symbol": "NIFTY26D0825950CE",
                        "transaction_type": "BUY",
                        "average_price": 0.0,
                        "filled_quantity": 0,
                        "pending_quantity": 0,
                        "status_message": "Insufficient margin.",
                        "status_message_raw": "RMS:Margin Exceeds...",
                        "order_id": "261208000213163",
                        "order_ref_id": "private-reference",
                        "guid": "private-guid",
                        "tag": "supertrend_1m_bullish_25950ce",
                    },
                },
            }
        ],
    }

    sanitized = sanitize_external_payload(payload)

    assert sanitized["order_details"] == [
        {
            "order_id": "261208000213163",
            "status": "rejected",
            "trading_symbol": "NIFTY26D0825950CE",
            "transaction_type": "BUY",
            "quantity": 65,
            "average_price": 0.0,
            "filled_quantity": 0,
            "pending_quantity": 0,
            "status_message": "Insufficient margin.",
            "tag": "supertrend_1m_bullish_25950ce",
        }
    ]
    assert sanitized["order_details_status"] == "FETCHED"
    assert "placed_by" not in str(sanitized)
    assert "order_ref_id" not in str(sanitized)
    assert "guid" not in str(sanitized)
    assert "status_message_raw" not in str(sanitized)


def test_private_fields_are_removed_recursively_from_broker_and_gtt_payloads():
    payload = {
        "broker_response": {
            "data": {
                "placed_by": "7AAHPJ",
                "order_ref_id": "private-reference",
                "guid": "private-guid",
                "status_message_raw": "private raw message",
                "order_ids": ["261208000213163"],
            }
        },
        "gtt_order_details": [
            {
                "status": "FETCHED",
                "gtt_order_id": "GTT-123",
                "response": {
                    "data": [
                        {
                            "placed_by": "7AAHPJ",
                            "guid": "private-guid",
                            "status": "active",
                            "quantity": 65,
                        }
                    ]
                },
            }
        ],
    }

    sanitized = sanitize_external_payload(payload)

    assert sanitized["broker_response"]["data"] == {
        "order_ids": ["261208000213163"]
    }
    assert sanitized["gtt_order_details"][0]["response"]["data"] == [
        {"status": "active", "quantity": 65}
    ]
    assert sanitized["gtt_order_details"][0]["gtt_order_id"] == "GTT-123"


def test_failed_order_detail_lookup_keeps_fetch_failure_status():
    payload = {
        "order_details": [
            {
                "status": "FETCH_FAILED",
                "order_id": "261208000213163",
                "error": "Upstox details request failed.",
                "broker_error": {
                    "placed_by": "7AAHPJ",
                    "status_message_raw": "private raw message",
                },
            }
        ]
    }

    sanitized = sanitize_external_payload(payload)

    assert sanitized["order_details"][0]["status"] == "FETCH_FAILED"
    assert sanitized["order_details"][0]["order_id"] == "261208000213163"
    assert sanitized["order_details"][0]["broker_error"] == {}
