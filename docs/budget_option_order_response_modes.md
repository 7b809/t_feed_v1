# Budget-based option order response modes

The external endpoint `POST /api/external/v1/options/place-by-budget` accepts
an optional boolean `verbose` field. It defaults to `false`.

## Compact response (default)

When `verbose=false`, the response omits the full `matching_contracts` and
`selected_contracts` arrays. It retains:

- Underlying, expiry, option type, budget and execution settings.
- Matching and selected counts.
- The selected instrument summary (and `selected_instruments` when
  `max_orders` selects multiple contracts).
- Margin summary.
- Placement result for each selected instrument, including broker order IDs,
  compact order details, placement status and execution status.
- Failure/guard information needed to understand a blocked or failed placement.

Example request:

```json
{
  "underlying_key": "NSE_INDEX|Nifty 50",
  "budget_min": 100,
  "budget_max": 150,
  "option_type": "CE",
  "lot": 2,
  "execute": true
}
```

Example compact placement outcome:

```json
{
  "placement_status": "ACCEPTED",
  "execution_status": "REJECTED",
  "order_response": {
    "status": "placed",
    "placement_status": "ACCEPTED",
    "execution_status": "REJECTED",
    "order_ids": ["261208000438680"],
    "order_details": [
      {
        "order_id": "261208000438680",
        "status": "rejected",
        "quantity": 130,
        "filled_quantity": 0,
        "rejection_reason": "Insufficient funds"
      }
    ],
    "quantity_mode": "LOTS",
    "requested_lots": 2,
    "resolved_lot_size": 65,
    "quantity": 130
  }
}
```

The broker's actual status and rejection reason are preserved. An accepted
placement request is not the same as a filled trade. The outer
`successful_orders` count records successful order-service submissions;
inspect each placement's `execution_status` to determine whether the broker
filled, rejected, or left the order open.

## Full response

Send `"verbose": true` to preserve the existing full response, including
`matching_contracts`, `selected_contracts`, full selected contract metadata,
and the complete underlying order-service response/context.

```json
{
  "underlying_key": "NSE_INDEX|Nifty 50",
  "budget_min": 100,
  "budget_max": 150,
  "option_type": "CE",
  "lot": 2,
  "execute": true,
  "verbose": true
}
```

The response mode only changes serialization. It does not change option-chain
retrieval, expiry selection, premium filtering, contract ranking, lot-size
resolution, margin calculation, daily-profit checks, or order submission.
