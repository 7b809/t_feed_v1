# External Trading API Reference

> **Repository:** `7b809/t_feed_v1`  
> **Branch reviewed:** `sandbox_v1`  
> **Source revision reviewed:** `0ee78caf52e30132777951e2e219f19b3c350bd6`  
> **API prefix:** `/api/external/v1`  
> **Last source review:** 2026-12-08

This document describes the external server-to-server API exposed by `api/external_routes/`. It covers request authentication, request schemas, endpoint behavior, representative responses, error handling, and operational safety.

The examples use:

```text
https://sandbox.novag7.in
```

Replace that host with the actual deployment host when using another environment. The word `sandbox` in a hostname or branch name does **not** prove that the Upstox account is in sandbox mode.

---

## 1. Important trading safety

Several endpoints in this API can submit, cancel, or exit real broker orders.

Before calling a mutation endpoint, verify the deployed configuration and account:

- `UPSTOX_SANDBOX`: `false` means the Upstox SDK is configured for the live account.
- `TRADING_ENABLED`: must be understood before submitting regular orders or exits.
- `GTT_ENABLED` and `GTT_CANCEL_ENABLED`: separate GTT controls.
- `EXTERNAL_API_AUTH_ENABLED` and `EXTERNAL_API_SOURCE_TOKEN`: external API authentication.
- Check the actual Upstox order book and positions before retrying an order whose response is missing, timed out, pending, or ambiguous.

A response saying an order was **accepted**, **placed**, or **submitted** is not proof that it was filled. Use the broker order book and order details to confirm `filled_quantity`, `pending_quantity`, `average_price`, and final status.

**Never blindly repeat a placement or exit request after a timeout or unknown response.** The broker may have received the first request even when this application could not confirm the result.

> The deployment was previously observed with `UPSTOX_SANDBOX=false` and `TRADING_ENABLED=true`. Re-check the current server configuration before any live request; this documentation does not assert the present runtime state.

---

## 2. Common request conventions

### 2.1 Authentication

The external router is mounted with a shared authentication dependency. When `EXTERNAL_API_AUTH_ENABLED=true`, every external request must include the configured 32-character secret as `api_token` in the JSON request body.

Example:

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN"
}
```

Do not commit the real token, put it in source code, or share it in logs/screenshots.

When authentication is enabled:

| Condition | HTTP response |
|---|---:|
| Missing token | 401 |
| Token is not a 32-character string | 401 |
| Token does not match configured secret | 401 |
| Server secret is not configured as exactly 32 characters | 503 |
| Authentication disabled by configuration | Authentication dependency allows the request without checking a token |

The token is read from the JSON body, not from an Authorization header. Do not omit `api_token` just because an endpoint's Pydantic model does not list it; the external router dependency reads the raw request body.

### 2.2 Headers

Use these headers for JSON requests:

```http
Content-Type: application/json
Accept: application/json
```

### 2.3 cURL pattern

```bash
curl -X POST "https://sandbox.novag7.in/api/external/v1/ENDPOINT" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json" \
  -d '{"api_token":"REPLACE_WITH_YOUR_32_CHARACTER_TOKEN"}'
```

All routes documented in this file are POST routes. The external API router applies authentication to the complete `/api/external/v1` subtree.

### 2.4 HTTP status interpretation

| HTTP status | Meaning in this API |
|---|---|
| 200 | Request processed; inspect the JSON `status` and broker order details |
| 207 | Partial success; some items/legs/positions may have succeeded while others failed |
| 400 | Request validation or service/business-rule failure |
| 401 | External API token missing or invalid |
| 403 | Trading disabled or broker/account permission restriction |
| 409 | Conflict or operation cannot safely proceed in the current state |
| 502 | Broker/upstream failure or unconfirmed operation outcome |
| 503 | Required service/configuration temporarily unavailable |

FastAPI validation errors may use its standard `detail` array format. Other endpoints often return an object such as `{"detail":{"error":"..."}}`.

---

## 3. Endpoint index

Base URL: `https://sandbox.novag7.in/api/external/v1`

### Orders

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/orders/place` | Legacy single regular order |
| POST | `/orders/place-service` | Direct single order or budget-filtered option workflow |
| POST | `/orders/cancel/bulk` | Cancel multiple order IDs |
| POST | `/orders/partial-exit` | Exit a requested number of lots from an original order |
| POST | `/orders/exit-by-ids` | Exit multiple tracked original order IDs |
| POST | `/orders/exit-all` | Exit account positions, optionally filtered by tag/segment |
| POST | `/orders/{order_id}/cancel` | Cancel one order |
| POST | `/orders/{order_id}/exit` | Square off the remaining filled quantity of one tracked order |
| POST | `/orders/order-book` | Fetch current trading-day Upstox order book |

### Options

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/options/contracts` | Fetch nearest-expiry CE and PE option contracts |
| POST | `/options/expiries` | Fetch available expiries |
| POST | `/options/place-by-budget` | Preview or place option orders selected by premium range or rounded ATM strike |

### Portfolio

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/portfolio/today-pnl` | Today's realised/unrealised P&L status |

### GTT

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/gtt/place` | Place one BUY GTT |
| POST | `/gtt/place-dual` | Place two GTT legs (plain + trailing-SL) |
| POST | `/gtt/modify` | Modify SL and/or target on an existing GTT |
| POST | `/gtt/cancel` | Cancel one GTT |
| POST | `/gtt/cancel/bulk` | Cancel multiple GTTs |
| POST | `/gtt/cleanup` | Run orderflow GTT cleanup for supplied IDs |

---

# 4. Regular order APIs

## 4.1 Place one regular order — legacy route

**Endpoint**

```http
POST /api/external/v1/orders/place
```

This route delegates to the existing `OrderService.place_order()` implementation and uses the `PlaceOrderRequest` model.

### Request fields

| Field | Type | Required | Rules / behavior |
|---|---|---:|---|
| `api_token` | string | When auth enabled | 32-character external API token |
| `instrument_token` | string | Yes | Instrument key, e.g. `NSE_FO|42900`; 3–100 characters |
| `trading_symbol` | string | No | Optional display symbol; max 100 |
| `segment` | string | No | Optional segment; max 30 |
| `quantity` | integer | No | Absolute units; positive; configured default applies |
| `lot` | integer | No | Number of lots, minimum 1; use instead of `quantity` |
| `symbol` | string | No | Underlying symbol used for lot-size fallback |
| `lot_size_override` | integer | No | Explicit lot size for lot-based placement |
| `transaction_type` | string | No | Only `BUY` is accepted by this request model |
| `product` | string | No | `I`, `D`, or `MTF`; configured default applies |
| `order_type` | string | No | `MARKET`, `LIMIT`, `SL`, `SL-M` |
| `validity` | string | No | `DAY` or `IOC` |
| `price` | number | No | Default 0; LIMIT requires greater than 0; MARKET requires 0 |
| `trigger_price` | number | No | Default 0; SL/SL-M require greater than 0 |
| `disclosed_quantity` | integer | No | Default 0; cannot be negative |
| `is_amo` | boolean | No | Default false |
| `slice` | boolean | No | Default false on this legacy request |
| `tag` | string | No | Optional broker tag; max 40 |
| `verbose` | boolean | No | Default false; true requests the full legacy response instead of compact summary |

**Quantity rule:** send either `lot` or `quantity`, not both. If `lot` is supplied, the service resolves lot size (explicit override first, then instrument/symbol resolver) and calculates the absolute quantity.

### Example A — BUY 2 lots

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_token": "NSE_FO|42900",
  "trading_symbol": "NIFTY26D0827850CE",
  "lot": 2,
  "symbol": "NIFTY",
  "transaction_type": "BUY",
  "product": "I",
  "order_type": "MARKET",
  "validity": "DAY",
  "price": 0,
  "trigger_price": 0,
  "is_amo": false,
  "slice": false,
  "verbose": false
}
```

### Example B — BUY a fixed quantity

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_token": "NSE_FO|42900",
  "quantity": 65,
  "transaction_type": "BUY",
  "product": "I",
  "order_type": "MARKET",
  "price": 0
}
```

### Example C — LIMIT order

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_token": "NSE_FO|42900",
  "lot": 1,
  "symbol": "NIFTY",
  "transaction_type": "BUY",
  "product": "I",
  "order_type": "LIMIT",
  "price": 12.5,
  "validity": "DAY"
}
```

### Example D — Stop-loss limit order

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_token": "NSE_FO|42900",
  "lot": 1,
  "symbol": "NIFTY",
  "transaction_type": "BUY",
  "product": "I",
  "order_type": "SL",
  "price": 10.0,
  "trigger_price": 10.5,
  "validity": "DAY"
}
```

### Example E — Stop-loss market order

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_token": "NSE_FO|42900",
  "lot": 1,
  "symbol": "NIFTY",
  "transaction_type": "BUY",
  "product": "I",
  "order_type": "SL-M",
  "trigger_price": 10.5,
  "validity": "DAY"
}
```

### Compact success response

The compact response is designed to preserve both placement acceptance and execution state:

```json
{
  "status": "placed",
  "placement_status": "ACCEPTED",
  "execution_status": "FILLED",
  "order_ids": ["BROKER_ORDER_ID"],
  "order_details": [
    {
      "order_id": "BROKER_ORDER_ID",
      "status": "complete",
      "instrument_token": "NSE_FO|42900",
      "trading_symbol": "NIFTY26D0827850CE",
      "transaction_type": "BUY",
      "quantity": 130,
      "average_price": 12.5,
      "filled_quantity": 130,
      "pending_quantity": 0
    }
  ],
  "quantity_mode": "LOTS",
  "requested_lots": 2,
  "resolved_lot_size": 65,
  "quantity": 130,
  "sandbox": false,
  "persistence": {
    "local_saved": true,
    "mongo_saved": true,
    "file_name": "YYYY-MM-DD.json"
  }
}
```

The values above are an illustrative shape. Actual IDs, prices, lot size, broker status, persistence result, and sandbox flag are runtime values.

### Verbose response

Set `"verbose": true` to request the full legacy placement response. It may include the normalized broker response and additional execution/persistence context. The exact broker response fields depend on the Upstox SDK response; clients should not assume every optional field is always present.

### Important validation and failure cases

- Supplying both `lot` and `quantity` is rejected.
- MARKET with non-zero `price` is rejected.
- LIMIT with `price <= 0` is rejected.
- SL or SL-M with `trigger_price <= 0` is rejected.
- `transaction_type` other than BUY is rejected by this legacy request model.
- Trading-disabled, daily-profit guard, token, broker, or persistence failures may prevent or complicate placement.

---

## 4.2 Place one regular order or budget option order — service route

**Endpoint**

```http
POST /api/external/v1/orders/place-service
```

This route accepts two different request shapes:

1. **Direct order:** include `instrument_token`.
2. **Budget option workflow:** include at least one of `budget_min`, `budget_max`, or `option_type`.

The route decides which workflow to run from the presence of those budget-selection fields.

### A. Direct order request fields

| Field | Type | Default | Description |
|---|---|---|---|
| `api_token` | string | — | External API token when auth enabled |
| `instrument_token` | string | Required | Upstox instrument key |
| `order_type` | string/null | auto | `MARKET`, `LIMIT`, `SL`, `SL-M`; service may infer from entry/SL |
| `transaction_type` | string | `BUY` | `BUY` or `SELL` |
| `product` | string | `D` | `D` or `I` |
| `lot` | integer | 1 | Lots to place; minimum 1 |
| `entry` | number/null | null | Limit price or offset from LTP |
| `sl` | number/null | null | Stop-loss trigger or LTP offset; promotes order to SL/SL-M |
| `sl_market` | boolean | false | Use SL-M when SL is set |
| `sl_limit` | number/null | null | Explicit SL limit price |
| `symbol` | string/null | null | Underlying symbol for lot-size resolution |
| `is_offset` | boolean | false | Treat entry/SL values as offsets from live LTP |
| `lot_size_override` | integer/null | null | Explicit lot-size override |
| `validity` | string | `DAY` | `DAY` or `IOC` |
| `is_amo` | boolean | false | After-market order |
| `tag` | string/null | null | Broker order tag; max 40 characters |
| `disclosed_quantity` | integer | 0 | Disclosed quantity |
| `slice_order` | boolean | true | Enable Upstox slicing |
| `algo_name` | string/null | null | Optional algo identifier forwarded to broker |
| `verbose` | boolean | false | Adds response-mode flag for direct order; budget workflow uses compact/verbose response behavior |

### Direct order example — MARKET at live LTP reference

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_token": "NSE_FO|42900",
  "transaction_type": "BUY",
  "product": "I",
  "lot": 2,
  "symbol": "NIFTY",
  "order_type": "MARKET",
  "validity": "DAY",
  "slice_order": true,
  "verbose": false
}
```

### Direct order example — LIMIT using an absolute entry price

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_token": "NSE_FO|42900",
  "transaction_type": "BUY",
  "product": "I",
  "lot": 1,
  "entry": 12.5,
  "is_offset": false,
  "order_type": "LIMIT",
  "validity": "DAY"
}
```

### Direct order example — entry and SL as offsets from LTP

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_token": "NSE_FO|42900",
  "transaction_type": "BUY",
  "product": "I",
  "lot": 1,
  "entry": 1.0,
  "sl": 2.0,
  "is_offset": true,
  "sl_market": true,
  "validity": "DAY"
}
```

When `is_offset=true`, `entry` and `sl` are offsets from the live LTP according to the service's price-resolution logic. Do not send an absolute price while claiming it is an offset.

### Direct order success response

The route returns the service's structured result, with a `verbose` boolean added:

```json
{
  "status": "SUCCESS",
  "verbose": false,
  "order_ids": ["BROKER_ORDER_ID"],
  "order_details": [
    {
      "order_id": "BROKER_ORDER_ID",
      "status": "complete",
      "instrument_token": "NSE_FO|42900",
      "trading_symbol": "NIFTY26D0827850CE",
      "transaction_type": "BUY",
      "quantity": 130,
      "average_price": 12.5,
      "filled_quantity": 130,
      "pending_quantity": 0
    }
  ],
  "lot_size": 65,
  "quantity": 130,
  "sandbox": false
}
```

This is a representative response contract; service context and persistence fields vary by result.

### Direct order structured failure

The service failure contract includes the stage that failed:

```json
{
  "detail": {
    "error": "A human-readable failure message",
    "code": "UDAPI_ERROR_OR_INTERNAL_CODE",
    "category": "auth",
    "title": "Failure title",
    "step": "LTP_FETCH",
    "property_path": null,
    "invalid_value": null,
    "remediation": "Refresh the access token and retry.",
    "broker_http_status": 401,
    "context": {
      "instrument_token": "NSE_FO|42900"
    },
    "action": "place-order"
  }
}
```

The `step` can identify where processing failed, for example validation, API client initialization, lot-size resolution, LTP fetch, price resolution, request build, order placement, or persistence.

### B. Budget option workflow request fields

A budget request is detected when any of `budget_min`, `budget_max`, or `option_type` is present. Missing or null values for the following fields are filled by the route defaults:

| Field | Default | Description |
|---|---|---|
| `underlying_key` | `NSE_INDEX|Nifty 50` | Underlying index key |
| `budget_min` | configured `BUGDET_MIN` (default 60) | Minimum option LTP, inclusive; ignored when `use_atm_strike=true` |
| `budget_max` | configured `BUGDET_MAX` (default 70) | Maximum option LTP, inclusive; ignored when `use_atm_strike=true` |
| `use_atm_strike` | `false` | When true, round underlying LTP to the option-chain strike interval and select that strike; budget values are ignored |
| `execute` | true on this route | true submits selected orders; false previews |
| `option_type` | Required | `CE` or `PE` |
| `expiry` | null | Expiry keyword/date; auto-discovered if omitted |
| `offset_override` | null | Override option-chain strike window |
| `max_orders` | 1 | Number of contracts, 1–10 |
| `lot` | 1 | Lots per selected contract |
| `transaction_type` | `BUY` | `BUY` or `SELL` |
| `product` | `D` | `D` or `I` |
| `order_type` | `MARKET` | `MARKET` or `LIMIT` |
| `validity` | `DAY` | `DAY` or `IOC` |
| `is_amo` | false | After-market order |
| `tag` | null | Optional broker tag |
| `slice_order` | true | Enable order slicing |
| `strict_lot_size` | true | Require a valid lot size |
| `verbose` | false | Full service response when true; compact response when false |

**Important:** the premium budget is the inclusive per-contract option-chain LTP range. It is **not** the total order value, lot premium, or required margin.

### Budget example A — preview only (safe discovery; no orders submitted)

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "budget_min": 60,
  "budget_max": 70,
  "option_type": "CE",
  "execute": false,
  "max_orders": 3,
  "lot": 1,
  "transaction_type": "BUY",
  "product": "I",
  "order_type": "MARKET",
  "validity": "DAY",
  "verbose": true
}
```

### Budget example B — execute one matching contract

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "budget_min": 60,
  "budget_max": 70,
  "option_type": "PE",
  "execute": true,
  "max_orders": 1,
  "lot": 1,
  "transaction_type": "BUY",
  "product": "I",
  "order_type": "MARKET",
  "validity": "DAY",
  "verbose": false
}
```

### Budget preview response

```json
{
  "status": "PREVIEW",
  "mode": "PREVIEW",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "option_type": "CE",
  "budget_range": {
    "min": 60,
    "max": 70
  },
  "matching_contracts_count": 2,
  "selected_contracts_count": 2,
  "matching_contracts": [
    {
      "instrument_key": "NSE_FO|INSTRUMENT_KEY",
      "trading_symbol": "OPTION_SYMBOL",
      "ltp": 64.5,
      "lot_size": 65,
      "premium_per_lot": 4192.5
    }
  ],
  "note": "Preview only; no orders were submitted."
}
```

The actual service can return additional chain, selection, margin, and diagnostic fields. The compact response mode is intended to reduce chain-wide output; `verbose=true` retains the full service payload.

### Budget execution response — compact mode

The route's compact mode selects the lowest-priced matching contract from the service's match list and retains execution evidence. Depending on the returned result, fields can include:

```json
{
  "status": "SUCCESS",
  "matching_contracts_count": 3,
  "match": {
    "instrument_key": "NSE_FO|INSTRUMENT_KEY",
    "trading_symbol": "OPTION_SYMBOL",
    "ltp": 65.0,
    "lot_size": 65
  },
  "mode": "EXECUTE",
  "selected_contracts_count": 1,
  "selected_instrument_key": "NSE_FO|INSTRUMENT_KEY",
  "placement_results": [
    {
      "status": "SUCCESS",
      "placement_status": "ACCEPTED",
      "execution_status": "FILLED",
      "order_response": {
        "status": "placed",
        "placement_status": "ACCEPTED",
        "execution_status": "FILLED",
        "order_ids": ["BROKER_ORDER_ID"],
        "order_details": [
          {
            "order_id": "BROKER_ORDER_ID",
            "status": "complete",
            "filled_quantity": 65,
            "pending_quantity": 0
          }
        ]
      }
    }
  ],
  "successful_orders": 1,
  "failed_orders": 0
}
```

The precise compact keys are conditional on what the service returns. If there are no matching contracts, the route preserves the service's `NO_MATCHES` result rather than manufacturing a match.

### Budget partial success

When the service reports `PARTIAL_SUCCESS`, the endpoint returns HTTP 207. Inspect every placement result; do not assume all selected orders were accepted.

```json
{
  "status": "PARTIAL_SUCCESS",
  "successful_orders": 1,
  "failed_orders": 1,
  "placement_results": [
    {
      "status": "SUCCESS",
      "instrument_key": "NSE_FO|FIRST_KEY",
      "order_response": {
        "status": "placed",
        "placement_status": "ACCEPTED",
        "execution_status": "OPEN",
        "order_ids": ["BROKER_ORDER_ID"]
      }
    },
    {
      "status": "FAILED",
      "instrument_key": "NSE_FO|SECOND_KEY",
      "step": "ORDER_PLACEMENT",
      "error": {
        "error_code": "BROKER_ERROR",
        "message": "Broker rejected this order."
      }
    }
  ]
}
```

### Budget validation and error cases

- `budget_min` and `budget_max` must be finite positive numbers.
- `budget_max` must be greater than or equal to `budget_min`.
- `option_type` must be CE or PE.
- `transaction_type` must be BUY or SELL.
- `product` must be D or I.
- `order_type` must be MARKET or LIMIT.
- `validity` must be DAY or IOC.
- `max_orders` must be an integer from 1 through 10.
- `lot` must be a positive integer.
- `offset_override`, when supplied, must be finite and non-negative.
- Unsupported underlying, option-chain failure, daily-profit guard, or broker rejection can return a structured failure.

---

## 4.3 Cancel multiple regular orders

**Endpoint**

```http
POST /api/external/v1/orders/cancel/bulk
```

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "order_ids": [
    "ORDER_ID_1",
    "ORDER_ID_2"
  ]
}
```

Rules:

- `order_ids` must contain 1–50 values.
- The service removes duplicate IDs before processing.
- Each order is processed independently; one failure does not prevent the result list from reporting other IDs.

### Representative response

```json
{
  "results": [
    {
      "order_id": "ORDER_ID_1",
      "status": "cancelled"
    },
    {
      "order_id": "ORDER_ID_2",
      "status": "error",
      "error": "Order is already in a final state.",
      "broker_error": {
        "message": "Broker error details"
      }
    }
  ]
}
```

The exact per-order success body is returned by the order service. Always inspect each item in `results`.

---

## 4.4 Cancel one regular order

**Endpoint**

```http
POST /api/external/v1/orders/{order_id}/cancel
```

Example:

```bash
curl -X POST \
  "https://sandbox.novag7.in/api/external/v1/orders/ORDER_ID_1/cancel" \
  -H "Content-Type: application/json" \
  -d '{"api_token":"REPLACE_WITH_YOUR_32_CHARACTER_TOKEN"}'
```

There is no additional request body field besides `api_token`.

The route delegates to `OrderService.cancel_order(order_id)`. The result is the service's cancellation response. A final/complete/cancelled/rejected/expired order may not be cancellable; inspect the broker error and order book.

---

## 4.5 Partial exit by original order ID and lots

**Endpoint**

```http
POST /api/external/v1/orders/partial-exit
```

This endpoint exits a requested number of lots associated with one original Upstox order ID. It uses current position state, original filled quantity, prior filled exits, and pending exit orders to calculate whether the requested quantity is still available.

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "order_id": "ORIGINAL_BUY_ORDER_ID",
  "lots_to_exit": 1
}
```

| Field | Type | Rules |
|---|---|---|
| `order_id` | string | Required; 1–100 characters; original Upstox order ID |
| `lots_to_exit` | integer | Required; 1–1000 |

### Processing rules

1. The original order is retrieved and checked.
2. Instrument, product, original side, filled quantity, and lot size are resolved.
3. A lock is acquired for the instrument and product to prevent overlapping partial exits.
4. An audit record is written before broker mutation.
5. Current net position is checked; it must not already be flat and its direction must match the original order.
6. Requested exit quantity must not exceed the original order's unexited filled quantity.
7. Existing pending exit quantities are reserved before determining available quantity.
8. The exit order is submitted and then its broker order status is fetched.
9. A terminal result triggers a fresh position check and releases the lock. A non-terminal or unconfirmed result retains the lock.

### Representative response — pending order

```json
{
  "status": "PENDING",
  "partial_exit_id": "LOCAL_PARTIAL_EXIT_UUID",
  "original_order_id": "ORIGINAL_BUY_ORDER_ID",
  "exit_order_id": "BROKER_EXIT_ORDER_ID",
  "instrument_token": "NSE_FO|42900",
  "trading_symbol": "NIFTY26D0827850CE",
  "product": "I",
  "lots_to_exit": 1,
  "lot_size": 65,
  "requested_quantity": 65,
  "transaction_type": "SELL",
  "filled_quantity": 0,
  "pending_quantity": 65,
  "remaining_quantity": null,
  "order_details": {
    "order_id": "BROKER_EXIT_ORDER_ID",
    "status": "open",
    "quantity": 65,
    "filled_quantity": 0,
    "pending_quantity": 65
  },
  "lock_retained": true
}
```

The status value is derived from the broker status. For example, an open broker order can be returned as `OPEN`; a complete fill is returned as `COMPLETED`; partial fills as `PARTIALLY_FILLED`; and rejected/failed orders as `REJECTED`.

### Representative response — completed

```json
{
  "status": "COMPLETED",
  "partial_exit_id": "LOCAL_PARTIAL_EXIT_UUID",
  "original_order_id": "ORIGINAL_BUY_ORDER_ID",
  "exit_order_id": "BROKER_EXIT_ORDER_ID",
  "requested_quantity": 65,
  "transaction_type": "SELL",
  "filled_quantity": 65,
  "pending_quantity": 0,
  "remaining_quantity": 65,
  "lock_retained": false
}
```

### Important conflict and failure cases

| HTTP | Situation |
|---:|---|
| 400 | Original order/position validation fails, no available quantity, requested lots exceed remaining quantity, or current position is flat |
| 409 | Another partial exit is active or a prior broker outcome is still unconfirmed |
| 502 | Broker submission outcome or post-submission status cannot be confirmed |

Example safe conflict:

```json
{
  "detail": {
    "error": "A partial exit is already in progress or has an unconfirmed broker outcome. Check its execution record and broker order book before retrying."
  }
}
```

Example unknown submission outcome:

```json
{
  "detail": {
    "error": "Upstox placement outcome is unknown. The instrument lock was retained; check the broker order book and this execution record before retrying."
  }
}
```

**Do not retry while `lock_retained=true`, while an exit order has pending quantity, or while the broker outcome is unknown.** Reconcile the exit order in the broker order book first.

> **Source/deployment verification note:** the reviewed branch implementation currently constructs the partial-exit request as a MARKET order with `price=0`. A previously observed deployed response in this project showed a LIMIT order at ₹0.05. Those behaviors do not match. Verify that the deployed server is running the reviewed branch revision before relying on the order-type details. The request payload documented above is the stable public contract.

---

## 4.6 Exit multiple tracked original order IDs

**Endpoint**

```http
POST /api/external/v1/orders/exit-by-ids
```

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "order_ids": [
    "ORIGINAL_ORDER_ID_1",
    "ORIGINAL_ORDER_ID_2"
  ]
}
```

Rules: `order_ids` must contain 1–50 IDs. Duplicate IDs are removed by the service.

### Representative response

```json
{
  "results": [
    {
      "order_id": "ORIGINAL_ORDER_ID_1",
      "status": "exit_submitted",
      "source_order_id": "ORIGINAL_ORDER_ID_1",
      "exit_order_ids": ["EXIT_ORDER_ID_1"],
      "quantity_requested": 65,
      "transaction_type": "SELL"
    },
    {
      "order_id": "ORIGINAL_ORDER_ID_2",
      "status": "error",
      "error": "An earlier exit order is still pending."
    }
  ]
}
```

This endpoint exits orders tracked by this application. An ID that is not tracked as an order placed by this service is refused by the ID-specific exit implementation. It also refuses to create a second exit while an earlier exit is still pending.

---

## 4.7 Exit all account positions

**Endpoint**

```http
POST /api/external/v1/orders/exit-all
```

This is an account-position exit operation. It is **not** a bulk cancel endpoint for all pending entry orders.

### Request — all positions

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN"
}
```

### Request — filter by tag

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "tag": "my_trading_strategy"
}
```

### Request — filter by segment

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "segment": "FO"
}
```

### Request — filter by tag and segment

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "tag": "my_trading_strategy",
  "segment": "FO"
}
```

| Field | Type | Rules |
|---|---|---|
| `tag` | string/null | Optional; max 40 characters |
| `segment` | string/null | Optional; max 20 characters |

The application calls the official Upstox Exit All Positions REST operation and stores an audit record. The broker operation can affect positions opened outside this application as well. Confirm the scope before submitting.

### Success response

```json
{
  "status": "exit_all_submitted",
  "broker_status": "success",
  "order_ids": [
    "EXIT_ORDER_ID_1",
    "EXIT_ORDER_ID_2"
  ],
  "errors": [],
  "summary": {
    "total": 2,
    "success": 2,
    "error": 0
  },
  "broker_response": {
    "status": "success",
    "data": {
      "order_ids": [
        "EXIT_ORDER_ID_1",
        "EXIT_ORDER_ID_2"
      ]
    }
  },
  "persistence": {
    "local_saved": true,
    "mongo_saved": true
  }
}
```

### Partial-success response

HTTP status is **207** when the broker reports partial success or returns per-position errors.

```json
{
  "status": "exit_all_partial_success",
  "broker_status": "partial_success",
  "order_ids": [
    "EXIT_ORDER_ID_1"
  ],
  "errors": [
    {
      "instrument_key": "NSE_FO|SOME_KEY",
      "message": "Position could not be exited"
    }
  ],
  "summary": {
    "total": 2,
    "success": 1,
    "error": 1
  },
  "broker_response": {
    "status": "partial_success"
  },
  "persistence": {
    "local_saved": true,
    "mongo_saved": true
  }
}
```

The error item shape is broker-defined and may differ from the illustrative example. Always inspect `errors`, `summary`, and `order_ids`.

### Exit all versus pending-order cancellation

- `/orders/exit-all`: exits current account positions.
- `/orders/cancel/bulk`: cancels the supplied pending order IDs.
- `/orders/{order_id}/cancel`: cancels one order.
- There is no `cancel-all` endpoint in the reviewed external order router. Retrieve the order book, identify cancellable pending IDs, then call bulk cancel with those IDs.

---

## 4.8 Fetch current trading-day broker order book

**Endpoint**

```http
POST /api/external/v1/orders/order-book
```

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN"
}
```

No filters are accepted by this route. It fetches the official current-trading-day Upstox order book. Filter the returned `data` array locally by `order_id`, instrument, side, or status.

### Success response

```json
{
  "status": "success",
  "source": "upstox",
  "scope": "current_trading_day",
  "http_status": 200,
  "count": 1,
  "data": [
    {
      "order_id": "BROKER_ORDER_ID",
      "instrument_token": "NSE_FO|42900",
      "trading_symbol": "NIFTY26D0827850CE",
      "transaction_type": "BUY",
      "quantity": 130,
      "average_price": 12.5,
      "filled_quantity": 130,
      "pending_quantity": 0,
      "status": "complete"
    }
  ],
  "metadata": null
}
```

The `data` records are Upstox broker records; their optional fields depend on the broker response.

### Error response examples

Upstox error:

```json
{
  "detail": {
    "error": "Upstox rejected the order-book request.",
    "broker_error": {
      "http_status": 401,
      "upstox_response": {
        "status": "error"
      }
    }
  }
}
```

Temporary service failure:

```json
{
  "detail": {
    "error": "The Upstox broker order book is temporarily unavailable."
  }
}
```

---

# 5. Option-chain APIs

## 5.1 Fetch nearest-expiry option contracts

**Endpoint**

```http
POST /api/external/v1/options/contracts
```

### Request fields

| Field | Type | Default | Description |
|---|---|---|---|
| `api_token` | string | — | External API token when auth enabled |
| `underlying_key` | string | Required | Index key, e.g. `NSE_INDEX|Nifty 50` |
| `expiry` | string/null | null | Expiry keyword or `YYYY-MM-DD`; auto-discovered when omitted |
| `offset_override` | number/null | null | Non-negative strike-range override |
| `include_market_data` | boolean | true | Include LTP, volume, OI, bid/ask, previous OI |
| `include_greeks` | boolean | true | Include vega, theta, gamma, delta, IV, POP |
| `include_metadata` | boolean | true | Include symbol, lot size, tick size, weekly/segment/exchange metadata |

### Example

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "expiry": null,
  "include_market_data": true,
  "include_greeks": true,
  "include_metadata": true
}
```

### Response

The route returns the option-contract service result. A successful result contains CE and PE contract collections, underlying details, and optional fields according to the include flags.

Representative shape:

```json
{
  "status": "SUCCESS",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "underlying_symbol": "NIFTY",
  "underlying_ltp": 0,
  "expiry_used": "YYYY-MM-DD",
  "ce_contracts": [
    {
      "instrument_key": "NSE_FO|INSTRUMENT_KEY",
      "expiry": "YYYY-MM-DD",
      "strike_price": 0,
      "instrument_type": "CE",
      "moneyness": "ATM",
      "strike_offset": 0,
      "market_data": {
        "ltp": 0,
        "volume": 0,
        "oi": 0,
        "bid_price": 0,
        "ask_price": 0
      },
      "greeks": {
        "delta": 0,
        "gamma": 0,
        "theta": 0,
        "vega": 0,
        "iv": 0,
        "pop": 0
      },
      "metadata": {
        "trading_symbol": "OPTION_SYMBOL",
        "lot_size": 0,
        "tick_size": 0,
        "segment": "NSE_FO",
        "exchange": "NFO"
      }
    }
  ],
  "pe_contracts": []
}
```

The zero values are placeholders, not market values. Exact optional keys and collection sizes depend on the option-chain response and the three include flags.

---

## 5.2 Fetch available expiries

**Endpoint**

```http
POST /api/external/v1/options/expiries
```

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "underlying_key": "NSE_INDEX|Nifty 50"
}
```

### Response

The route returns the service result with the available expiries ordered nearest first. Representative shape:

```json
{
  "status": "SUCCESS",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "expiries": [
    "YYYY-MM-DD",
    "YYYY-MM-DD"
  ]
}
```

The exact response key names are determined by `get_available_expiries()`; inspect the returned payload rather than assuming a fixed number of expiries.

---

## 5.3 Place option orders by budget

**Endpoint**

```http
POST /api/external/v1/options/place-by-budget
```

This endpoint uses the same budget-filtered option-order service described in [Section 4.2](#b-budget-option-workflow-request-fields). Its request model defaults differ slightly from `/orders/place-service`:

`use_atm_strike` is an optional boolean and defaults to `false`. When true, the service rounds the underlying LTP to the nearest strike interval inferred from the fetched option chain (half-up at exact midpoints), selects the exact rounded CE/PE strike, and ignores `budget_min` and `budget_max` for validation and selection. The selected option's LTP is still needed for enrichment and LIMIT pricing. If the rounded strike is absent from the fetched chain, the result is `NO_MATCHES`.

| Field | Default on this route |
|---|---|
| `underlying_key` | service default NIFTY |
| `execute` | false (preview only) |
| `max_orders` | 1 |
| `lot` | 1 |
| `transaction_type` | BUY |
| `product` | D |
| `order_type` | MARKET |
| `validity` | DAY |
| `verbose` | false |

### Preview example

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "budget_min": 60,
  "budget_max": 70,
  "option_type": "CE",
  "execute": false,
  "max_orders": 2,
  "lot": 1,
  "transaction_type": "BUY",
  "product": "I",
  "verbose": true
}
```

### Execute example

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "budget_min": 60,
  "budget_max": 70,
  "option_type": "PE",
  "execute": true,
  "max_orders": 1,
  "lot": 1,
  "transaction_type": "BUY",
  "product": "I",
  "order_type": "MARKET",
  "validity": "DAY",
  "verbose": false
}
```

### ATM strike example — budget values are ignored

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "underlying_key": "NSE_INDEX|Nifty 50",
  "budget_min": 60,
  "budget_max": 70,
  "option_type": "CE",
  "use_atm_strike": true,
  "execute": false,
  "max_orders": 1,
  "lot": 1,
  "verbose": true
}
```

When `use_atm_strike=true`, the service derives the smallest positive gap between
available strikes as the strike interval, then rounds the underlying LTP to the
nearest interval using half-up rounding (an exact midpoint rounds upward).
For example, spot 26,125 with a 50-point interval rounds to 26,150.
The selection is based on the underlying index price, not the option premium.
The chosen CE/PE contract must exist at that exact rounded strike; if it does
not, the result is `NO_MATCHES`. Budget values are not used for filtering or
range validation in this mode. The selected option's own LTP is still required
for the existing response enrichment and LIMIT-order price handling.

Possible non-error outcomes include:

- `PREVIEW`: preview generated, no broker order submitted.
- `NO_MATCHES`: no contract matched the premium range, or the rounded ATM strike was unavailable.
- `SUCCESS`: execution completed without a reported partial failure.
- `PARTIAL_SUCCESS`: one or more placements succeeded and one or more failed; HTTP 207.

---

# 6. Portfolio API

## 6.1 Today's P&L status

**Endpoint**

```http
POST /api/external/v1/portfolio/today-pnl
```

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN"
}
```

The route takes no business filters. It returns the daily-profit-guard service's current P&L status.

### Response

The exact payload is generated by `get_today_pnl_status()` and may include realised/unrealised P&L, configured target, lockout state, and guard metadata. Representative shape:

```json
{
  "status": "success",
  "realised_pnl": 0,
  "unrealised_pnl": 0,
  "total_pnl": 0,
  "target": 2000,
  "guard_enabled": true,
  "trading_locked": false
}
```

These are example field names/values to illustrate the concept, not a guarantee of the exact runtime schema. Use the actual service response as authoritative.

### Error response

```json
{
  "detail": {
    "error": "Today's portfolio P&L is temporarily unavailable."
  }
}
```

A `DailyProfitGuardError` returns its own HTTP status and includes its error code and details.

---

# 7. GTT APIs

GTT endpoints are separate from regular order endpoints. The GTT service has its own configuration switches and broker lifecycle. A GTT placement response means the GTT request was accepted/created; it does not mean the underlying entry order has already executed.

## 7.1 Place one BUY GTT

**Endpoint**

```http
POST /api/external/v1/gtt/place
```

### Request fields

| Field | Type | Required/default | Description |
|---|---|---|---|
| `api_token` | string | When auth enabled | External API token |
| `instrument_key` | string | Required | Instrument key |
| `trading_symbol` | string | Optional | Display symbol |
| `entry` | number/null | Optional | Entry price; when supplied must be between SL and target |
| `target` | number | Required | Target price |
| `stoploss` | number | Required | Stop-loss price |
| `lot` | integer | 1 | 1–1000 lots |
| `lot_size` | integer | Optional | Explicit lot size |
| `product` | string | I | I, D, or MTF |
| `transaction_type` | string | BUY | Only BUY accepted |
| `source_order_id` | string | Optional | Source order correlation |
| `isolation_id` | string | Optional | Isolation/correlation identifier |

For a BUY GTT, `target > stoploss`. If `entry` is provided, it must satisfy `stoploss < entry < target`.

### Example

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_key": "NSE_FO|42900",
  "trading_symbol": "NIFTY_OPTION_SYMBOL",
  "entry": 100,
  "stoploss": 90,
  "target": 120,
  "lot": 1,
  "product": "I",
  "transaction_type": "BUY",
  "source_order_id": "OPTIONAL_SOURCE_ORDER_ID",
  "isolation_id": "OPTIONAL_CORRELATION_ID"
}
```

The route returns the GTT service response. GTT broker IDs and rule details are broker/service generated.

---

## 7.2 Place two GTT legs — plain and trailing SL

**Endpoint**

```http
POST /api/external/v1/gtt/place-dual
```

Exactly two `order_configs` are required:

- Index 0: plain SL + target.
- Index 1: SL + target + trailing-SL gap.

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "instrument_key": "NSE_FO|42900",
  "order_configs": [
    {
      "sl": 2,
      "target": 5,
      "entry": null
    },
    {
      "sl": 2,
      "target": 5,
      "trail_sl": 1,
      "entry": null
    }
  ],
  "lot": 1,
  "transaction_type": "BUY",
  "product": "I",
  "symbol": "NIFTY",
  "is_offset": true
}
```

### Request fields

| Field | Type | Default/rules |
|---|---|---|
| `instrument_key` | string | Required |
| `order_configs` | array | Exactly two items |
| `order_configs[].sl` | number | Required |
| `order_configs[].target` | number | Required |
| `order_configs[].trail_sl` | number/null | Optional; intended for leg 2 |
| `order_configs[].lot` | number/null | Optional per-leg lot override |
| `order_configs[].entry` | number/null | Optional absolute entry when not using offsets |
| `lot` | integer | Default 1 |
| `transaction_type` | string | Default BUY |
| `product` | string | Default I |
| `symbol` | string/null | Underlying for lot-size resolution |
| `is_offset` | boolean | Default true |
| `lot_size_override` | integer/null | Optional explicit lot size |

### Response scenarios

Both legs succeed: HTTP 200 and `status: "SUCCESS"`.

One leg succeeds and one fails: HTTP 207 and `status: "PARTIAL"`. Inspect each item in `orders[]`.

Both legs fail or a group-level step fails: structured 4xx/5xx error.

Representative partial response:

```json
{
  "status": "PARTIAL",
  "orders": [
    {
      "status": "SUCCESS",
      "step": "ORDER_PLACEMENT"
    },
    {
      "status": "FAILED",
      "step": "ORDER_PLACEMENT",
      "error": {
        "message": "Broker rejected this GTT leg."
      }
    }
  ]
}
```

The actual `orders[]` details are service-generated.

---

## 7.3 Modify an existing GTT

**Endpoint**

```http
POST /api/external/v1/gtt/modify
```

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "gtt_order_id": "GTT-REPLACE_WITH_ID",
  "sl_price": 95,
  "target_price": 125,
  "is_offset": false
}
```

| Field | Type | Description |
|---|---|---|
| `gtt_order_id` | string | Required existing Upstox GTT ID |
| `sl_price` | any/null | New SL trigger or offset |
| `target_price` | any/null | New target trigger or offset |
| `is_offset` | boolean | Default false; when true, values are interpreted relative to existing ENTRY price |

The service returns a structured result. Success is passed through; failure becomes an HTTP error with a `detail` object containing fields such as `error`, `code`, `step`, `remediation`, and `context`.

---

## 7.4 Cancel one GTT

**Endpoint**

```http
POST /api/external/v1/gtt/cancel
```

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "gtt_order_id": "GTT-REPLACE_WITH_ID"
}
```

The ID must match the `GTT-...` format and be 8–80 characters. The endpoint delegates to the GTT cancellation service and returns its broker/service result.

---

## 7.5 Cancel multiple GTTs

**Endpoint**

```http
POST /api/external/v1/gtt/cancel/bulk
```

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "gtt_order_ids": [
    "GTT-REPLACE_WITH_ID_1",
    "GTT-REPLACE_WITH_ID_2"
  ]
}
```

Rules:

- 1–20 IDs.
- Every ID must start with `GTT-` and be a valid identifier.
- Duplicate IDs are removed before processing.

The endpoint returns the cancellation service's per-order result. Inspect every result because bulk processing can contain individual failures.

---

## 7.6 GTT cleanup

**Endpoint**

```http
POST /api/external/v1/gtt/cleanup
```

This is the orderflow cleanup operation, not the same as ordinary GTT cancellation.

### Request

```json
{
  "api_token": "REPLACE_WITH_YOUR_32_CHARACTER_TOKEN",
  "gtt_order_ids": [
    "GTT-REPLACE_WITH_ID_1",
    "GTT-REPLACE_WITH_ID_2"
  ],
  "isolation_id": "OPTIONAL_CORRELATION_ID",
  "source_order_id": "OPTIONAL_SOURCE_ORDER_ID"
}
```

| Field | Type | Rules |
|---|---|---|
| `gtt_order_ids` | array[string] | 1–20 IDs; every ID must start with GTT- |
| `isolation_id` | string/null | Optional; max 200 |
| `source_order_id` | string/null | Optional; max 160 |

The operation is subject to the application's orderflow-cleanup configuration and service-level checks. Failure is returned as `detail.error` with a `cleanup` details object when available.

---

# 8. Error handling and response interpretation

## 8.1 Structured service failure

New service-backed endpoints use a structured failure contract. A failure is mapped to an HTTP status using the service's `error.http_status` when present, otherwise 502.

Representative response:

```json
{
  "detail": {
    "error": "Human-readable message",
    "code": "UDAPI_ERROR_CODE",
    "category": "broker",
    "title": "Broker error title",
    "step": "ORDER_PLACEMENT",
    "property_path": null,
    "invalid_value": null,
    "remediation": "Suggested remediation",
    "broker_http_status": 400,
    "context": {},
    "action": "place-order"
  }
}
```

`SUCCESS` and `PARTIAL_SUCCESS` pass through the shared helper. Some endpoints also explicitly allow non-error statuses such as `PREVIEW` and `NO_MATCHES`.

## 8.2 Placement status versus execution status

Do not collapse these into one field:

| Field | Meaning |
|---|---|
| `placement_status: ACCEPTED` | Broker accepted the placement request |
| `execution_status: OPEN` | Order is not yet fully executed |
| `execution_status: FILLED` | Broker reports a complete fill |
| `execution_status: PARTIALLY_FILLED` | Some quantity filled; remainder may still be pending |
| `execution_status: REJECTED` | Broker rejected the order |
| `execution_status: CANCELLED` | Order was cancelled |
| `execution_status: EXPIRED` | Order expired |
| `execution_status: UNKNOWN` | The response did not establish a known execution state |

Always inspect the per-order `status`, `filled_quantity`, and `pending_quantity`.

## 8.3 Unknown broker outcome

A timeout, transport failure, or failure while fetching post-placement details does not prove that the broker rejected the request.

Recommended reconciliation sequence:

1. Do not resubmit the mutation.
2. Call `POST /orders/order-book`.
3. Search for the order using the instrument, transaction side, quantity, time, and any known order ID.
4. If an order ID is known, inspect its broker status through the available order details workflow.
5. For partial exits, inspect the partial-exit audit and current position; respect the retained lock.
6. Only retry after confirming the original request did not create a live/pending order.

## 8.4 Common validation/broker failure causes

- Invalid or URL-incorrect instrument key.
- Invalid order type, product, validity, side, price, or trigger price.
- Lot size cannot be resolved or quantity is not valid.
- Insufficient margin/funds.
- Market closed or order type unavailable in current session.
- Access token expired/invalid.
- Static IP or account permission restriction.
- Upstox rate limit.
- Trading disabled by application configuration.
- Daily-profit guard blocks a new entry.
- Existing pending exit or current position no longer matches the original order.

The exact error code, HTTP status, and remediation are returned by the service/broker and can vary by operation.

---

# 9. Recommended integration workflows

## 9.1 Safe regular-order workflow

1. Confirm runtime mode and trading switches out-of-band.
2. Fetch today's P&L status if the strategy uses the daily guard.
3. Use option-chain/contract metadata to verify the instrument key and lot size.
4. Submit the order once.
5. Store the returned order ID(s).
6. Fetch the order book and reconcile execution state.
7. Do not treat acceptance as fill confirmation.

## 9.2 Safe budget-option workflow

1. Call `/options/place-by-budget` or `/orders/place-service` with `execute=false`.
2. Review the matching contracts, LTP, lot size, premium per lot, and required-margin estimate.
3. Confirm the selected contract and quantity.
4. Submit once with `execute=true`.
5. Inspect every `placement_results[]` entry.
6. Reconcile each returned broker order ID against the order book.

## 9.3 Safe partial-exit workflow

1. Identify the original filled order ID.
2. Check current position quantity and side.
3. Call `/orders/partial-exit` with the intended number of lots.
4. Record `partial_exit_id` and `exit_order_id`.
5. If `lock_retained=true`, do not submit another partial exit for the same instrument/product.
6. Reconcile the broker order until it is terminal.
7. Confirm the new position quantity after completion.

## 9.4 Exit-all workflow

1. Fetch and review current positions and order book.
2. Decide whether all positions or only a tag/segment should be exited.
3. Call `/orders/exit-all` once.
4. Inspect `summary`, `order_ids`, and `errors`.
5. Re-fetch positions and order book to verify actual square-off.
6. Separately cancel any pending entry orders that should not remain active; exit-all is not a cancel-all operation.

---

# 10. Source files and implementation map

| Concern | Source |
|---|---|
| External router mount and authentication dependency | `api/external_routes/__init__.py` |
| External order routes | `api/external_routes/orders.py` |
| External options and budget routes | `api/external_routes/options.py` |
| External GTT routes | `api/external_routes/gtt.py` |
| External portfolio route | `api/external_routes/portfolio.py` |
| External response sanitization and structured error mapping | `api/external_routes/_common.py` |
| Order request models | `models/order_models.py` |
| GTT request models | `models/gtt_models.py` |
| Order orchestration, cancellation, exit, exit-all | `services/order_service.py` |
| Direct Upstox order book and exit-all REST calls | `services/upstox_order_api.py` |
| Direct place-order service | `sandbox_services/place_order_service.py` |
| Budget-filtered option-order service | `sandbox_services/budget_option_order_service.py` |
| Partial-exit lifecycle and locking | `services/partial_exit_service.py` |
| Shared external API token validation | `core/external_api_auth.py` |
| Runtime trading/auth configuration | `core/config.py` |
| Application router registration and response middleware | `main.py` |

---

## 11. Documentation maintenance

Update this file whenever any of the following changes:

- External route path or HTTP method.
- Request model fields, defaults, validation, or allowed values.
- Authentication mechanism or token requirements.
- Broker operation or service delegation.
- HTTP status mapping or response shape.
- Order lifecycle, partial-exit locking, or retry behavior.
- Runtime flags that change whether an operation can submit broker requests.

When changing the API, update the implementation and this reference in the same change where practical. Treat the deployed OpenAPI schema and the deployed branch revision as the final authority for the running service.
