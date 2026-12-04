---
name: upstox-option-chain-analysis
description: Read-only Upstox index option-chain retrieval and structured analysis for NIFTY, BANKNIFTY, MIDCPNIFTY and SENSEX, including aggregate PCR, OI walls, buildup, ATM premiums, IV and Greeks.
category: Market Analysis
access: read-only
execution: direct-python
script: scripts/fetch_option_chain_analysis.py
result_schema: schemas/result.schema.json
---

# Upstox Option Chain Analysis

## Purpose and safety

Fetches the Upstox v2 put/call option chain and produces a structured analytical snapshot. This skill is strictly **read-only**:
- Calls only Upstox GET endpoints for option-chain and optional underlying quote data.
- Never places, modifies, cancels, or submits orders.
- Never converts an analytical trigger into an automatic trade.
- Levels are positioning observations from one snapshot, not guaranteed support/resistance or predictions.

## Supported indices

| CLI index | Upstox underlying instrument key | Default lot metadata | Strike step |
|---|---|---:|---:|
| NIFTY | NSE_INDEX\|Nifty 50 | 65 | 50 |
| BANKNIFTY | NSE_INDEX\|Nifty Bank | 30 | 100 |
| MIDCPNIFTY | NSE_INDEX\|NIFTY MID SELECT | 75 | 25 |
| SENSEX | BSE_INDEX\|SENSEX | 20 | 100 |

Lot sizes and strike intervals can change. Treat the configured lot size as informational metadata and verify current exchange contract specifications before using it for position sizing.

## Invocation

```bash
algoai run upstox-option-chain-analysis --result-format json
algoai run upstox-option-chain-analysis --result-format json \
  --script-args-json '["--index","NIFTY","--expiry","current_week","--window","12"]'
algoai run upstox-option-chain-analysis --result-format json \
  --script-args-json '["--index","BANKNIFTY","--expiry","next_week","--window","10"]'
