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
