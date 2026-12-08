# Lot-Based Partial Exit API

The lot-based partial-exit operation is separate from the existing full-exit endpoints. It accepts **only the original Upstox order ID**; tag-based lookup is not supported.

## Endpoints

| API | Endpoint |
|---|---|
| Internal | `POST /api/v1/orders/partial-exit` |
| External | `POST /api/external/v1/orders/partial-exit` |

## Request

```json
{
  "order_id": "ORIGINAL_UPSTOX_ORDER_ID",
  "lots_to_exit": 1
}
```

The first version submits a MARKET order. The service obtains the original order's instrument token, trading symbol, product and transaction side from Upstox; it does not trust caller-supplied instrument metadata.

## Execution flow

1. Fetch the original order details by `order_id`.
2. Require the original order to be fully filled, or partially filled with its unfilled remainder cancelled.
3. Resolve the instrument's lot size from the Upstox instruments master in strict mode.
4. Acquire a MongoDB lock for the instrument and product.
5. Fetch current Upstox positions and match the exact instrument token and product.
6. Fetch the broker order book and reserve quantity already committed to pending opposite-side orders.
7. Validate the original filled quantity, prior partial-exit fills, current signed net position, requested lots and available quantity.
8. Persist the execution audit before placing the opposite-side MARKET order with Upstox Place Order V3.
9. Fetch the exit order details and refresh the remaining position when the order reaches a terminal state.

## Safety and persistence

- No tag-based matching or tag aggregation.
- The exit side is derived from the signed net position: long = SELL, short = BUY.
- Requested quantity is `lots_to_exit * authoritative_lot_size`.
- The request is rejected if the requested quantity exceeds either the original order's remaining allocated filled quantity or the available net position after pending exits.
- MongoDB collections: `partial_exit_executions` (audit) and `partial_exit_locks` (in-flight/uncertain outcome lock).
- A lock is retained for pending orders and uncertain broker outcomes. A later request attempts to reconcile the prior exit order with Upstox before reusing the lock.
- The existing `/orders/{order_id}/exit`, `/orders/exit-by-ids` and `/orders/exit-all` APIs are not modified.

## Important

This operation submits a real opposite-side order when `TRADING_ENABLED=true` and `UPSTOX_SANDBOX=false`. The application currently reports live mode when sandbox mode is false. Verify the environment and position before calling it. A placement response is not proof of a fill; inspect the returned broker order details and execution audit.

## Example

For an original BUY order filled for 130 units with a lot size of 65, requesting one lot submits a SELL order for 65 units. The returned `remaining_quantity` is refreshed from Upstox after the exit order reaches a terminal state.
