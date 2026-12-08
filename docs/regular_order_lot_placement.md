# Regular order placement: quantity and lot modes

Both regular order endpoints use the same `PlaceOrderRequest` model and
`OrderService.place_order` implementation:

- Internal: `POST /api/v1/orders/place`
- External: `POST /api/external/v1/orders/place`

The existing absolute-quantity request remains supported:

```json
{
  "instrument_token": "NSE_FO|42760",
  "trading_symbol": "NIFTY 25950 CE 08 DEC 26",
  "quantity": 130,
  "tag": "strategy-entry"
}
```

To place by lots, send `lot` instead of `quantity`:

```json
{
  "instrument_token": "NSE_FO|42760",
  "trading_symbol": "NIFTY 25950 CE 08 DEC 26",
  "lot": 2,
  "tag": "strategy-entry"
}
```

The service resolves the lot size using the shared
`sandbox_services.lot_size_resolver.resolve_lot_size` implementation. It
checks the Upstox instruments master first and uses the shared symbol map as
fallback. Supported index fallback mappings include NIFTY (65), BANKNIFTY
(30), and SENSEX (20). These fallback values are configuration data and should
be kept current with exchange contract specifications.

An optional `symbol` can be supplied when the trading symbol does not make
the underlying clear. An optional `lot_size_override` is also available for
an explicit override.

The API rejects requests that explicitly include both `quantity` and `lot`.
The resulting broker order is always submitted with an absolute unit quantity.
The response includes `quantity_mode`, `requested_lots`,
`resolved_lot_size`, and the final `quantity`.

External API authentication continues to use `api_token` in the request body
when enabled; it is not part of the order model.


## Compact and verbose placement responses

Both regular placement endpoints accept an optional boolean `verbose` field.
It defaults to `false`.

- `verbose=false` returns a compact response with `placement_status`,
  `execution_status`, broker order IDs, and selected per-order execution
  fields. A successful HTTP 200 placement response means the broker accepted
  the placement request; it does **not** mean the order filled.
- `verbose=true` returns the existing full placement response, including the
  original audit, broker response, persistence, and fetched order-detail data.

Example compact request:

```json
{
  "instrument_token": "NSE_FO|42760",
  "trading_symbol": "NIFTY 25950 CE 08 DEC 26",
  "lot": 2,
  "verbose": false
}
```

Example compact response:

```json
{
  "status": "placed",
  "placement_status": "ACCEPTED",
  "execution_status": "REJECTED",
  "order_ids": ["261208000417468"],
  "order_details": [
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
      "rejection_reason": "Insufficient funds"
    }
  ],
  "quantity_mode": "LOTS",
  "requested_lots": 2,
  "resolved_lot_size": 65,
  "quantity": 130
}
```

`execution_status` is summarized as `REJECTED`, `FILLED`,
`PARTIALLY_FILLED`, `OPEN`, `CANCELLED`, `EXPIRED`, or `UNKNOWN`.
The per-order `status` retains the broker's status in lowercase. If the
post-placement details lookup is unavailable, the response reports
`UNKNOWN` rather than assuming the order was filled or rejected.
