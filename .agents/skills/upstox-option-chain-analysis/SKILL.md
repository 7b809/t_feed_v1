---
name: option-analysis
aliases: upstox-option-chain-analysis
description: Read-only live Upstox index option-chain analysis for NIFTY, BANKNIFTY, MIDCPNIFTY and SENSEX, including PCR, OI buildup, support/resistance observations, ATM premiums, IV, Greeks and trigger levels.
category: Market Analysis
access: read-only
execution: direct-python
script: scripts/fetch_option_chain_analysis.py
result_schema: schemas/result.schema.json
---

# Upstox Option Chain Analysis

Primary CLI skill name: `option-analysis`. The legacy name `upstox-option-chain-analysis` remains a supported alias.

Use the short predefined command for routine analysis:

```bash
algoai run option-analysis
algoai run option-analysis --index BANKNIFTY --expiry next_week --window 10
algoai run option-analysis --result-format json
```

Defaults are NIFTY, nearest available expiry and a 12-interval strike window. The default text mode runs the validated handler first, then asks AGY to explain the result and include the complete JSON. JSON mode returns only the validated handler JSON.

## Purpose and safety

Fetches the Upstox v2 put/call option chain and produces a structured analytical snapshot. This skill is strictly **read-only**.

- Calls only Upstox GET endpoints for option-chain and optional underlying quote data.
- Never places, modifies, cancels, or submits orders.
- Never converts an analytical trigger into an automatic trade.
- Levels are positioning observations from one snapshot, not guaranteed support/resistance or predictions.
- Clearly separate returned market data from AI interpretation.

## Natural-language AlgoAI usage

This skill is available to the native AlgoAI agent through the normal skill discovery system. No MCP server or separate service is required.

Example:

```bash
algoai run "Analyse NIFTY option chain for current week and give the JSON response with AI explanation"
algoai run "Analyse BANKNIFTY option chain for next week, window 10"
algoai run "Compare SENSEX option-chain PCR and OI buildup for current month"
```

When the request is recognized as an option-chain analysis, AlgoAI:

1. Resolves the requested index, expiry and strike window from the natural-language prompt.
2. Uses defaults of NIFTY, nearest expiry and window 12 when those values are omitted.
3. Executes this skill's declared direct-Python handler through the native AlgoAI JSON runner.
4. Loads the current Upstox token through the existing AlgoAI token manager.
5. Validates the returned payload against `schemas/result.schema.json`.
6. Passes the validated JSON to AGY for an explanation, including the original JSON in the response.

For raw machine-readable JSON without an AI explanation, use the named-skill CLI form:

```bash
algoai run upstox-option-chain-analysis --result-format json \
  --script-args-json '["--index","NIFTY","--expiry","current_week","--window","12"]'
```

## Supported indices

| CLI index | Upstox underlying instrument key | Default lot metadata | Strike step |
|---|---|---:|---:|
| NIFTY | `NSE_INDEX|Nifty 50` | 65 | 50 |
| BANKNIFTY | `NSE_INDEX|Nifty Bank` | 30 | 100 |
| MIDCPNIFTY | `NSE_INDEX|NIFTY MID SELECT` | 75 | 25 |
| SENSEX | `BSE_INDEX|SENSEX` | 20 | 100 |

Lot sizes and strike intervals can change. Treat configured lot size as informational metadata and verify current exchange contract specifications before using it for position sizing.

## Supported expiry values

- `nearest`
- `current_week`
- `next_week`
- `far_week`
- `current_month`
- `next_month`
- `far_month`
- Explicit date in `YYYY-MM-DD` format

The natural-language router recognizes these aliases with spaces or underscores. If expiry is not specified, it uses `nearest`, matching the Python handler's default.

## Authentication and token lifecycle

Authentication uses the repository's existing Upstox token provider; this skill does not implement a separate token store or token-rotation process.

- Under normal `algoai run` execution, the launcher injects the token loaded from the shared MongoDB token manager as `UPSTOX_ACCESS_TOKEN`.
- When invoked directly with Python, the script calls `algoai.core.token_manager.load_access_token()` with the repository `.env` path. That provider reads the latest token from `UPSTOX_APP_V2.app_tokens` (document `_id: upstox_access_token`) on each invocation.
- The skill never prints the token or writes it to disk.
- Daily OAuth refresh/rotation remains the responsibility of the existing token-refresh application or scheduled process that updates the MongoDB document. This skill only reads the current document.
- The `.env` file is used only by the existing provider to obtain MongoDB connection configuration; do not print or expose its contents.

## Standalone diagnostic invocation

```bash
python3 .agents/skills/upstox-option-chain-analysis/scripts/fetch_option_chain_analysis.py \
  --index NIFTY --expiry current_week --window 12
```

## Interpretation rules

- Explain PCR and OI positioning as observations, not deterministic direction.
- Identify strongest returned support/resistance observations and explain that price confirmation is required.
- Describe ATM premiums, IV and Greeks using only returned values.
- Mention every relevant `data_quality.warnings` item.
- If `status` is `error`, explain the error and do not infer market direction.
- Do not fabricate missing values or claim independent validation of the calculations.
- Always state that the skill is read-only and does not place trades.
