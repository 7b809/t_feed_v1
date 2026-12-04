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
| NIFTY | `NSE_INDEX|Nifty 50` | 65 | 50 |
| BANKNIFTY | `NSE_INDEX|Nifty Bank` | 30 | 100 |
| MIDCPNIFTY | `NSE_INDEX|NIFTY MID SELECT` | 75 | 25 |
| SENSEX | `BSE_INDEX|SENSEX` | 20 | 100 |

Lot sizes and strike intervals can change. Treat the configured lot size as informational metadata and verify current exchange contract specifications before using it for position sizing.

## Invocation

Run through AlgoAI:

```bash
algoai run upstox-option-chain-analysis --result-format json
algoai run upstox-option-chain-analysis --result-format json \
  --script-args-json '["--index","NIFTY","--expiry","current_week","--window","12"]'
algoai run upstox-option-chain-analysis --result-format json \
  --script-args-json '["--index","BANKNIFTY","--expiry","next_week","--window","10"]'
```

Standalone diagnostic invocation:

```bash
python3 .agents/skills/upstox-option-chain-analysis/scripts/fetch_option_chain_analysis.py \
  --index NIFTY --expiry current_week --window 12
```

## Authentication and token lifecycle

Authentication uses the repository's existing Upstox token provider; this skill does not implement a separate token store or token-rotation process.

- Under normal `algoai run` execution, the launcher injects the token loaded from the shared MongoDB token manager as `UPSTOX_ACCESS_TOKEN`.
- When invoked directly with Python, the script calls `algoai.core.token_manager.load_access_token()` with the repository `.env` path. That provider reads the latest token from `UPSTOX_APP_V2.app_tokens` (document `_id: upstox_access_token`) on each invocation.
- The skill never prints the token or writes it to disk.
- Daily OAuth refresh/rotation remains the responsibility of the existing token-refresh application or scheduled process that updates the MongoDB document. This skill only reads the current document.
- The `.env` file is used only by the existing provider to obtain MongoDB connection configuration; do not print or expose its contents.

## Antigravity MCP integration

A local stdio MCP bridge is available at `mcp_server.py` in this skill directory. It delegates to the same `algoai run upstox-option-chain-analysis` command and does not implement another Upstox client or token provider.

Tools exposed to Antigravity:

- `analyze_option_chain(index, expiry, window)`: fetches and analyzes a single live snapshot.
- `get_supported_indices()`: returns the supported index metadata.
- `get_supported_expiries()`: returns the supported relative expiry aliases.

The bridge accepts no token, MongoDB URL, arbitrary command, script path, or API URL from tool arguments. It rejects any result that does not explicitly contain `"read_only": true`. It does not expose order-management operations.

See [Antigravity MCP setup](../../../../docs/antigravity-upstox-mcp.md) for installation and workspace configuration instructions.

## Result contract

The JSON output follows `schemas/result.schema.json`. A successful result has `status: "ok"`, `read_only: true`, and `error: null`. Failed invocations return a structured error. Consumers must check `status`, `error`, and `data_quality.warnings` before interpreting analytics.

PCR, OI buildup, Greeks, support/resistance observations, and trigger levels describe the returned snapshot only. They are not independently validated forecasts or trading instructions.
