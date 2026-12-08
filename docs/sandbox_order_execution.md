# Sandbox order execution

## Scope

Automatic sandbox placement is restricted to the first eligible confirmed **1-minute BUY** Supertrend signal for an isolation event. Existing Supertrend signal selection, snapshot handling, entry/SL/target calculations, WebSocket subscriptions and non-1m/SELL plan notifications remain intact.

## Environment

Configure these values in the deployment `.env` file. Do not commit real credentials.

| Variable | Default | Purpose |
|---|---:|---|
| `SANDBOX_BASE_URL` | empty | Sandbox API base URL |
| `SANDBOX_API_KEY` | empty | Secret API token |
| `SANDBOX_ORDERS_ENABLED` | `false` | Controls the API `execute` flag |
| `SANDBOX_UNDERLYING_KEY` | `NSE_INDEX|Nifty 50` | Underlying instrument |
| `SANDBOX_BUDGET_MIN` | `30` | Minimum budget |
| `SANDBOX_BUDGET_MAX` | `60` | Maximum budget |
| `SANDBOX_LOT` | `1` | Lots |
| `SANDBOX_HTTP_TIMEOUT_SECONDS` | `20` | HTTP timeout |

When `SANDBOX_ORDERS_ENABLED=false`, the placement endpoint is called with `execute=false`; the response is archived as preview-only and does not start exit monitoring.

## Placement contract

The service calls `POST {SANDBOX_BASE_URL}/api/external/v1/options/place-by-budget`. The option type is derived from the selected signal instrument and must be CE or PE. The tag is deterministic for the signal event. A placement is accepted only when the response is HTTP 2xx and includes a non-empty `order_id`, `status=placed`, and `placement_status=ACCEPTED`. `execution_status` is not required.

The complete response is archived in the 1-minute signal plan JSON. The API token is excluded from logs and persisted request metadata. Placement is claimed before the POST using a persistent exclusive claim file; ambiguous outcomes are not automatically retried to avoid duplicate orders.

## Proxy exit model

After an accepted order, the service monitors fresh live-feed LTP ticks for the **signal-source instrument**. It compares those ticks with the existing signal-plan Stop-Loss and Target:

- LTP at or below Stop-Loss triggers `STOP_LOSS`.
- LTP at or above Target triggers `TARGET`.

The purchased contract can differ from the signal instrument. Its own price is not used as the trigger. The service calls `POST {SANDBOX_BASE_URL}/api/v1/orders/exit-by-ids` with the actual sandbox order ID, archives the response, and sends the lifecycle notification to the configured private Telegram chat only.

An exclusive persistent exit claim is written before the POST. Subsequent ticks cannot issue another exit request, including after an ambiguous network error or application restart. This intentionally favours duplicate prevention over automatic retry; an unknown exit outcome requires manual reconciliation with the sandbox service. A successful HTTP response means the exit request response was received, not independently verified final broker fill/position closure.

## Monitoring and audit

Placement and exit state, signal metadata, order ID, request metadata (without API token), full response body, timestamps and errors are saved in the existing `data/isolated/sandbox_services/YYYYMMDD` plan JSON. Sandbox order and exit Telegram messages are sent to `TELEGRAM_CHAT_ID` only; they do not use the group notification dispatcher.
