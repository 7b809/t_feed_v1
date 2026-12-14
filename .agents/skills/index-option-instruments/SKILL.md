---
name: index-option-instruments
aliases: index-instruments, option-instrument-list
description: Return the underlying index instrument and valid CE/PE option contracts within a configurable point range around live spot, without option-chain analysis or trading signals.
category: Market Data
access: read-only
execution: direct-python
script: scripts/fetch_index_instruments.py
result_schema: schemas/result.schema.json
---

# Index Option Instruments

This skill identifies valid instruments only. It returns a JSON array containing the underlying index and all available CE/PE contracts for the selected expiry whose strike prices fall inside the inclusive spot-price range.

## Default invocation

```bash
algoai run index-option-instruments --index NIFTY
algoai run index-option-instruments --index SENSEX
```

The short command uses the index's configured `range_points` and resolves the nearest available future expiry automatically. Stdout is always the schema-validated JSON array, including when `--result-format` is omitted.

## Overrides

```bash
algoai run index-option-instruments --index NIFTY --range 1000
algoai run index-option-instruments --index NIFTY --expiry current_week
algoai run index-option-instruments --index NIFTY --expiry 2026-12-31
algoai run index-option-instruments --index SENSEX --range 1500 --expiry next_month
```

Supported expiry selectors are `nearest` (default), `current_week`, `next_week`, `far_week`, `current_month`, `next_month`, `far_month`, and an explicit `YYYY-MM-DD` date. For `nearest`, the handler requests all contracts and selects the earliest expiry that has not passed in Asia/Kolkata. For API expiry aliases, the handler asks Upstox for that expiry family and selects the earliest future expiry returned. An explicit date must match the returned contract expiry.

`--range` is a positive number of index points and overrides the configured default. The lower and upper strike boundaries are inclusive.

## Index mapping and defaults

The mapping, default ranges, and reference strike intervals live in `config/index_mapping.json`, separate from the Python handler. The ranges and intervals are configuration defaults, not claims about current exchange specifications. Actual returned contracts are authoritative: the handler never generates synthetic strikes or rejects valid contracts merely because an interval assumption differs.

## Data flow

1. Resolve the index's configured underlying instrument key and trading symbol.
2. Read the live spot LTP from Upstox V3 `/v3/market-quote/ltp`.
3. Fetch actual option contracts from Upstox V2 `/v2/option/contract` using the underlying key and, when requested, the expiry selector.
4. Resolve one expiry, discard expired or mismatched-underlying records, and keep only CE/PE contracts with strikes inside `spot ± range_points`.
5. Sort by strike ascending, CE before PE at the same strike, and append the underlying index last.
6. Emit only `instrument_key` and `trading_symbol` per item. The CLI validates the complete array against `schemas/result.schema.json`.

## Output contract

Each array item has exactly two string fields:

- `instrument_key`
- `trading_symbol`

No spot, expiry, PCR, OI, Greeks, analysis, direction, recommendation, or order fields are emitted. A successful response with no matching option contracts still includes the underlying index record.

## Authentication and safety

- Read-only: performs only Upstox GET requests.
- Uses the existing AlgoAI token manager; the shared launcher injects `UPSTOX_ACCESS_TOKEN`.
- Never places, modifies, cancels, or submits orders.
- Never calculates PCR, OI metrics, option-chain analysis, or trading signals.
- Never prints or persists the access token.
- HTTP/API failures are written to stderr; the handler emits an empty JSON array and exits unsuccessfully. A token-loading failure in the shared launcher is reported by the launcher before handler execution.

## Standalone diagnostic invocation

```bash
python3 .agents/skills/index-option-instruments/scripts/fetch_index_instruments.py --index NIFTY
```

For standalone use, set `UPSTOX_ACCESS_TOKEN` in the process environment. The normal AlgoAI CLI path is preferred because it loads the current token through the shared MongoDB token provider.
