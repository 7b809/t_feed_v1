---
name: hedge-order-booking
aliases: options-hedge-entry, options-hedge-exit
description: Place and manage two-leg index option hedge spreads with hedge-first entry, short-first exit, fill reconciliation and force-order testing.
category: Trading
access: write-capable
execution: direct-python
script: scripts/hedge_order_booking.py
result_schema: schemas/result.schema.json
---

# Hedge Order Booking

This skill manages a two-leg index option spread through the official Upstox Python SDK. It does not use raw HTTP clients, urllib, or the requests package.

## Entry

Dry-run preview is the default:

```bash
algoai run hedge-order-booking --operation ENTRY --index NIFTY --expiry YYYY-MM-DD --short-instrument-key 'NSE_FO|...' --hedge-instrument-key 'NSE_FO|...' --quantity 65
```

Live execution requires both explicit flags:

```bash
algoai run hedge-order-booking --operation ENTRY --index NIFTY --expiry YYYY-MM-DD --short-instrument-key 'NSE_FO|...' --hedge-instrument-key 'NSE_FO|...' --quantity 65 --execute --allow-write
```

Entry sequence: BUY hedge first, verify fills, then SELL short only for the confirmed hedge fill quantity. If the short fills less than the hedge, the excess hedge quantity is sent for unwind.

## Exit

The ENTRY result returns a `position_id`, persisted under `~/.algoai/hedge_positions/` with restrictive permissions.

```bash
algoai run hedge-order-booking --operation EXIT --position-id <id>
algoai run hedge-order-booking --operation EXIT --position-id <id> --execute --allow-write
```

Exit sequence: BUY back short first; then SELL hedge only for the confirmed short-exit quantity. Unclosed quantities remain recorded for another EXIT attempt.

## API transport

- Uses the project's shared Upstox SDK client/token manager.
- Contract validation uses `upstox_client.OptionsApi.get_option_contracts()`.
- Order submission/cancellation uses `upstox_client.OrderApiV3`.
- Order status polling uses `upstox_client.OrderApi.get_order_status()`.
- No raw `urllib`, `requests`, or custom HTTP calls are made by this skill.
- Cloudflare Error 1010 is not retried. The error output includes the Ray ID when supplied and advises contacting Upstox API support.
- Validation failures before order submission report `action_may_have_occurred=false`; an order API request attempt is tracked separately from an accepted order.

## Orders and parameters

- Exact Upstox instrument keys are required to avoid symbol ambiguity.
- Live ENTRY validates both contracts against Upstox option contracts for the selected underlying and expiry, including CE/PE identity, strike direction, lot size and expiry.
- Default order type is MARKET; use `--order-type LIMIT --short-price <price> --hedge-price <price>` for limit orders.
- Product defaults to intraday (`I`); `--product D` selects delivery.
- `--poll-seconds` controls bounded order-status polling (1-60 seconds).
- Result includes order IDs, status, fill quantity, average fill price, entry risk metrics where available, and realized P&L before charges where both exit legs reconcile.

## Force-order testing

`--force-order` is accepted only with `--execute --allow-write`. It bypasses execution-state sequencing gates for test purposes, but never bypasses contract identity validation or authentication. This can deliberately create naked or unmatched exposure. Use only with a controlled test account and small test quantity.

## Safety

- Dry-run never submits orders.
- Live orders require both `--execute` and `--allow-write`.
- Without force mode, rejected/zero-fill hedge blocks short entry; rejected/zero-fill short exit keeps hedge open.
- Order API errors are reported; never infer a fill from an accepted order ID.
- After each run, reconcile remaining quantities against the Upstox positions book. Charges, slippage and taxes are excluded from P&L.
