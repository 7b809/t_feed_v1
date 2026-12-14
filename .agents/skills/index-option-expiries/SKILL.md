---
name: index-option-expiries
aliases: option-expiry-dates, index-expiries
description: List all upcoming option expiry dates returned by Upstox for a configured underlying index.
category: Market Data
access: read-only
execution: direct-python
script: scripts/list_index_option_expiries.py
result_schema: schemas/result.schema.json
---

# Index Option Expiry Dates

This read-only skill returns a JSON list of unique upcoming expiry dates available from Upstox for the selected index.

## Invocation

```bash
algoai run index-option-expiries --index NIFTY
algoai run index-option-expiries --index BANKNIFTY
algoai run index-option-expiries --index FINNIFTY
algoai run index-option-expiries --index MIDCPNIFTY
algoai run index-option-expiries --index SENSEX
```

The index may also be supplied as its configured Upstox instrument key.

## Data retrieval

- Reads the configured underlying instrument mapping from `config/index_mapping.json`.
- Uses the AlgoAI token manager's `UPSTOX_ACCESS_TOKEN`.
- Calls Upstox `GET /v2/option/contract` for the underlying index without an expiry filter.
- Extracts unique valid expiry dates on or after today's date in Asia/Kolkata and sorts them ascending.
- Returns dates actually present in the provider response; it does not synthesize weekly/monthly dates or infer a schedule.
- Does not request quotes, calculate indicators, or place orders.

## Output

- `metadata`: index identity, generation timestamp, and number of upcoming expiries.
- `expiries`: JSON array of unique `YYYY-MM-DD` strings, earliest first.
- `data_quality`: complete/error status and errors.

## Authentication and safety

- Read-only; performs only an Upstox GET request.
- Uses the shared AlgoAI token manager. Never print or persist the access token.
- Provider or validation failures return a schema-valid error JSON object and a non-zero exit code.
