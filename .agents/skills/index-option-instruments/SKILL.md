---
name: index-option-instruments
aliases: index-instruments, option-instrument-list
description: Return the underlying index and valid CE/PE option contracts within a configurable point range around live spot, enriched with provider market quotes and Greeks.
category: Market Data
access: read-only
execution: direct-python
script: scripts/fetch_index_instruments.py
result_schema: schemas/result.schema.json
---

# Index Option Instruments

This read-only skill identifies valid instruments and enriches them with current market data. It returns a JSON object with metadata, an instruments array, and data-quality information.

## Default invocation

```bash
algoai run index-option-instruments --index NIFTY
algoai run index-option-instruments --index SENSEX
```

The short command uses the index's configured `range_points` and resolves the nearest available future expiry automatically. Stdout is schema-validated JSON.

## Overrides

```bash
algoai run index-option-instruments --index NIFTY --range 1000
algoai run index-option-instruments --index NIFTY --expiry current_week
algoai run index-option-instruments --index NIFTY --expiry 2026-12-31
algoai run index-option-instruments --index SENSEX --range 1500 --expiry next_month
```

Supported expiry selectors are `nearest` (default), `current_week`, `next_week`, `far_week`, `current_month`, `next_month`, `far_month`, and an explicit `YYYY-MM-DD` date. For `nearest`, the handler selects the earliest expiry that has not passed in Asia/Kolkata. An explicit date must match the returned contract expiry.

## Data retrieval stages

1. **Resolve underlying and expiry:** read the configured index mapping and first fetch the latest one-minute intraday candle through Upstox `HistoryV3Api`. If History V3 returns no candles (commonly after midnight before the next trading session) or fails, fall back to Upstox `MarketQuoteV3Api.get_market_quote_ohlc("I1", instrument_key=...)`. Use the newest valid `live_ohlc`/`prev_ohlc` close as spot, then resolve one valid future expiry.
2. **Identify valid instruments:** use the existing actual-contract filtering logic. Only CE/PE contracts for the configured underlying and selected expiry, with strikes inside the inclusive `spot ± range_points` boundaries, are retained. The underlying index is appended last.
3. **Fetch market data:** use the newest valid one-minute candle as the underlying spot for strike-range filtering. History V3 candles use their timestamp and close at candle index 4. The fallback Market Quote V3 OHLC request uses interval `I1` (one minute), selects the newer valid `live_ohlc` or `prev_ohlc` by its `ts` timestamp, and uses its `close`. Then request full market quotes from Upstox V3 in batches of up to 500 instruments. Fetch option Greeks from Upstox V3 in batches of up to 50 option instruments. No synthetic Greeks or derived option values are generated.
4. **Build and validate:** emit metadata, enriched instrument records, and data-quality details. Quote/Greeks failures do not remove otherwise valid instrument identifiers; unavailable values are `null`.

## Output fields

- `metadata`: index identity, live spot, selected expiry, range boundaries, session start (09:15 Asia/Kolkata), `end_time` from the latest valid one-minute candle timestamp for the underlying main index, candle source (`upstox_v3_intraday_1m_close` or `upstox_v3_market_quote_ohlc_I1`), generation timestamp, and total instrument count.
- Option `instruments`: instrument key, trading symbol, CE/PE type, strike, expiry, LTP, OI, volume, previous close, and provider Greeks (delta, gamma, theta, vega, IV).
- Underlying `instruments` record (last): index identity, LTP, volume, previous close, OHLC, and percentage change from previous close. Non-applicable OI/Greeks/strike/expiry fields are `null`.
- `data_quality`: complete/partial/error status, failed batch counts, missing quote/Greeks instrument keys, and concise provider errors.

The provider's IV value is preserved as returned; it is not rescaled or recalculated. Percentage change is calculated only from provider LTP and previous close. `start_time` is the regular session start (09:15 Asia/Kolkata). `end_time` is the timestamp of the newest valid one-minute candle fetched for the configured underlying index (the main index), not the fixed 15:30 session close, the system clock, or an option-contract candle. `spot_source` identifies whether the primary History V3 endpoint or the Market Quote V3 `I1` fallback supplied that candle. `generated_at` remains the actual response-generation time.

## Index mapping and defaults

The mapping, default ranges, and reference strike intervals live in `config/index_mapping.json`. Ranges and intervals are configuration defaults, not claims about current exchange specifications. Actual returned contracts are authoritative; the handler never generates synthetic strikes.

## Authentication and safety

- Read-only: performs only Upstox GET requests.
- Uses the existing AlgoAI token manager; the shared launcher injects `UPSTOX_ACCESS_TOKEN`.
- Never places, modifies, cancels, or submits orders.
- Never calculates PCR, OI metrics, option-chain analysis, or trading signals.
- Never prints or persists the access token.
- Underlying/contract resolution failures return a schema-valid error object and a non-zero exit. Market-data failures are partial results that preserve instrument identifiers.

## Standalone diagnostic invocation

```bash
python3 .agents/skills/index-option-instruments/scripts/fetch_index_instruments.py --index NIFTY
```

For standalone use, set `UPSTOX_ACCESS_TOKEN` in the process environment. The normal AlgoAI CLI path is preferred because it loads the current token through the shared MongoDB token provider.
