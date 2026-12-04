---
name: upstox-option-chain-analysis
description: Read-only live index option-chain analysis for NIFTY, BANKNIFTY, MIDCPNIFTY and SENSEX. Reports PCR, ATM implied straddle range, OI support/resistance, buildup classification and price triggers.
category: Market Analysis
access: read-only
execution: direct-python
script: scripts/fetch_option_chain_analysis.py
result_schema: schemas/result.schema.json
---

# Upstox Option Chain Analysis

## Purpose and safety

This skill retrieves market data and produces an analytical snapshot. It is strictly **read-only**:
- It may call Upstox option-chain and market-quote GET endpoints.
- It must never place, modify, cancel, or otherwise submit an order.
- It must not convert an analytical trigger into a trade recommendation or automatic execution.
- Treat all levels and triggers as observations from the supplied snapshot, not guaranteed support/resistance or predictions.

## Supported indices

| CLI index | Upstox underlying instrument key | Default lot metadata | Strike step |
|---|---|---:|---:|
| NIFTY | NSE_INDEX\|Nifty 50 | 65 | 50 |
| BANKNIFTY | NSE_INDEX\|Nifty Bank | 30 | 100 |
| MIDCPNIFTY | NSE_INDEX\|NIFTY MID SELECT | 75 | 25 |
| SENSEX | BSE_INDEX\|SENSEX | 20 | 100 |

Lot sizes can change. Verify current exchange contract specifications before using metadata for downstream calculations.

## Invocation

```bash
algoai run upstox-option-chain-analysis --result-format json
algoai run upstox-option-chain-analysis --result-format json \
  --script-args-json '["--index","NIFTY","--expiry","nearest","--window","12"]'
```

Arguments:
- `--index`: NIFTY (default), BANKNIFTY, MIDCPNIFTY, or SENSEX.
- `--expiry`: `nearest` (mapped to the API's `current_week`) or an explicit `YYYY-MM-DD` expiry date.
- `--window`: number of strike intervals on each side of ATM; default 12; must be positive.
- `--input-json`: optional local snapshot for deterministic offline analysis. It must contain `spot_ltp` and `rows`; optional keys are `index`, `expiry`, `atm_iv`, `pcr`, and `session_meta`.

The script reads `UPSTOX_ACCESS_TOKEN` or `UPSTOX_SANDBOX_TOKEN` from the environment, then checks the repository token manager/config fallback. Never print, commit, or include access tokens in output.

## Analysis definitions

- **PCR**: total Put OI divided by total Call OI across the returned chain. If Call OI is zero, PCR is unavailable.
- **ATM**: nearest strike-step multiple to spot; exact half-step ties round upward.
- **Implied straddle**: ATM Call LTP + ATM Put LTP. The displayed implied range is ATM strike ± that premium; it is a simple expiry-range approximation, not a probability interval.
- **Resistance candidates**: strikes at/above spot ranked by Call OI, then Call OI change.
- **Support candidates**: strikes at/below spot ranked by Put OI, then Put OI change.
- **Buildup classification**: positive OI change with negative/positive option-price change is Short/Long Buildup; negative OI change with positive/negative option-price change is Short Covering/Long Unwinding. Otherwise Neutral / Flat.
- **OI changes**: derived from `oi - prev_oi`. If Upstox does not provide `prev_oi`, the script currently falls back to current OI, so computed change is zero. Interpret that as unavailable/flat input quality, not proof of no activity.
- **Option price change**: `ltp - close_price` where close price is available; otherwise it is zero because close defaults to LTP.

## Output

The script prints one JSON object conforming to `schemas/result.schema.json`. Successful results use `status: "ok"`; errors use `status: "error"` and an error string. Results include spot/session fields, ATM/PCR/straddle metrics, OI levels, buildup labels and descriptive triggers. An empty chain, invalid API response, missing token, or API/network failure must be surfaced as an error.

## Offline testing

From the repository root:

```bash
python3 -m unittest discover \
  -s .agents/skills/upstox-option-chain-analysis/tests \
  -p 'test_*.py' -v
```

Tests use local fixtures and Python's standard library. They do not require a token, network access, or a virtual environment.
