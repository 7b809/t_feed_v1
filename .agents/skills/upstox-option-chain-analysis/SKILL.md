---
name: option-analysis
aliases: upstox-option-chain-analysis
description: Read-only live Upstox index option-chain analysis for NIFTY, BANKNIFTY, MIDCPNIFTY and SENSEX, including PCR, OI buildup, support/resistance observations, ATM premiums, IV, Greeks and trigger levels.
category: Market Analysis
access: read-only
execution: direct-python
script: scripts/fetch_option_chain_analysis.py
result_schema: schemas/result.schema.json
decision_schema: schemas/final_decision.schema.json
---

# Upstox Option Chain Analysis

Primary CLI skill name: `option-analysis`. The legacy name `upstox-option-chain-analysis` remains a supported alias.

Use the short predefined command for routine analysis:

```bash
algoai run option-analysis
algoai run option-analysis --index BANKNIFTY --expiry next_week --window 10
algoai run option-analysis --result-format json
```

Defaults are NIFTY, nearest available expiry and a 12-interval strike window. The default text mode runs the validated handler first, then asks AGY to explain the result and include the complete JSON. JSON mode returns only the validated handler JSON. The additional --final-decision flag returns a deterministic decision report as JSON only, including calculations and the complete original option-chain JSON.

## Purpose and safety

Fetches the Upstox v2 put/call option chain and produces a structured analytical snapshot. It independently validates underlying spot data with Upstox V3 LTP and one-minute OHLC quotes. This skill is strictly **read-only**.

- Calls only Upstox GET endpoints for option-chain and underlying quote validation.
- Uses `/v3/market-quote/ltp` for independent last price and previous-day close (`cp`).
- Uses `/v3/market-quote/ohlc?interval=I1` for current and previous one-minute OHLC candles.
- Compares option-chain spot against V3 LTP, checks previous close, validates OHLC bounds, checks LTP against the candle range, and rejects missing or stale candles (older than 180 seconds).
- Uses Python `requests` for every HTTP request.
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

## Deterministic final-decision mode

Examples:

    algoai run option-analysis --final-decision
    algoai run option-analysis --index BANKNIFTY --expiry current_week --window 12 --final-decision

This mode executes the existing option-chain handler once, validates its JSON, and calculates a deterministic assessment locally. It does not ask AGY to generate or alter the decision. Stdout contains one JSON object only; calculation explanations are JSON fields, and the complete validated source payload is preserved in market_data.complete_original_option_chain_json.

Decision meanings: CALL_BIAS means bullish underlying bias; PUT_BIAS means bearish underlying bias; NO_CLEAR_EDGE means evidence is missing, conflicting or too weak. Neither directional bias guarantees that an option premium will rise.

Scoring: PCR >= 1.15 contributes +2 bullish; PCR <= 0.75 contributes +2 bearish. Underlying session change >= +0.15% contributes +2 bullish; <= -0.15% contributes +2 bearish. Near-ATM buildup contributes one point only when mapped bullish classifications outnumber bearish classifications by at least two, or vice versa. A directional result requires at least two independent directional evidence groups and a score margin of at least two. Confidence is based on score margin and agreeing groups. Aggregate OI changes and support/resistance are disclosed as context, not treated as standalone directional proof. Source errors fail closed to NO_CLEAR_EDGE. The mode is strictly read-only.

## Interpretation rules

- Explain PCR and OI positioning as observations, not deterministic direction.
- Identify strongest returned support/resistance observations and explain that price confirmation is required.
- Describe ATM premiums, IV and Greeks using only returned values.
- Interpret heavy near-ATM OI additions using both OI change and option-premium change: rising OI with falling Call/Put premium indicates fresh writing (potential resistance/support respectively); rising OI with rising premium indicates Call/Put buying (bullish/bearish option-premium participation respectively).
- Treat these OI/price combinations as positioning observations only; they do not guarantee support, resistance or future underlying movement.
- Mention every relevant `data_quality.warnings` item.
- If `status` is `error`, explain the error and do not infer market direction.
- Do not fabricate missing values or claim independent validation of the calculations.
- Explain `spot_validation.status`: `OK` means every required comparison passed; `WARNING` means quotes disagree or a candle check failed; `UNAVAILABLE` means a required V3 source could not be read. Do not emit a directional final decision unless validation is `OK`.
- Always state that the skill is read-only and does not place trades.


## Event calendar and immutable market snapshots (algocli_v2)

The first event-aware data foundation is implemented separately from the deterministic scoring rules. See `EVENT_AWARE_DATA.md` for feed contracts, configuration and run commands.

- Event calendar collection is opt-in through explicitly configured HTTPS JSON feeds. Every accepted event requires a source URL, source timestamp and scheduled timestamp; verification state is retained and never automatically promoted to independently verified.
- Event duplicates are detected by normalized title and scheduled date. Existing event records are not overwritten.
- The Upstox snapshot archiver reuses this skill's existing token manager, `requests` GET-only market-data functions and V3 spot validation.
- Snapshot documents are immutable inserts containing capture time, resolved expiry, instrument key, strike coverage, spot validation, normalized option rows and calculated metrics.
- Missing OI/IV values remain null. Historical comparisons must use matching index, instrument, expiry and strike coverage.
- The archiver never calls order endpoints. The existing deterministic option-decision thresholds and scoring are unchanged.


## Live collection, MCP access and event-aware synthesis (algocli_v2)

The live collector is a separate scheduled process. Run `scripts/live_collector.py` once per scheduler tick. It archives immutable Upstox snapshots in MongoDB, writes timestamped JSON under `data/option_chain_live/`, and maintains a convenience latest JSON file. It calculates snapshot deltas only for compatible index, expiry, instrument and strike coverage.

Antigravity can retrieve evidence through the read-only MCP server in `services/mcp_server.py`. Available tools include latest/previous/history snapshots, event radar, past/upcoming events and event-to-market context. Configure the MCP client using the repository's Python environment and the same MongoDB settings. The MCP service must have read-only MongoDB permissions.

For event-aware reports, retrieve the current market snapshot, previous compatible snapshot, bounded history, and past/live/future event radar. Assess:
- Whether spot movement and option positioning are directionally consistent with a sourced event.
- Whether fresh CE writing or PE unwinding is visible in compatible snapshot deltas.
- Whether ATM IV and premiums changed around an upcoming or recently occurred event.
- Whether comparable historical event windows show a similar repricing pattern, only when the data coverage is compatible.

Every statement must be classified as `SOURCED_FACT`, `CALCULATED_METRIC` or `AI_INTERPRETATION`. Include source URL, source timestamp and verification state for event facts; include market capture timestamps and spot validation for market facts. A temporal relationship is not proof of causation. If event feeds or comparable historical snapshots are unavailable, state that explicitly.

Keep the existing `CALL_BIAS`, `PUT_BIAS` and `NO_CLEAR_EDGE` scoring unchanged. Event impact is a separate assessment and must not change the deterministic decision. Do not infer or estimate missing historical OI/IV. Use Python `requests` for HTTP requests; no other HTTP client is permitted. All Upstox access remains GET-only.


## Event intelligence workflow

When event context is relevant to an option-chain analysis, use the read-only market MCP tools if they are available:

1. Retrieve upcoming/past scheduled events with `get_live_event_radar`, `get_upcoming_events` and `get_past_events`.
2. Retrieve breaking headlines separately with `get_breaking_market_news`; pass the tracked Upstox instrument key when known. Do not interpret a headline's publication time as the time the underlying event occurred.
3. Prioritize high-impact events and determine whether their source-provided scheduled time overlaps the NSE/BSE market session. If no reliable event time or trading calendar is available, state that overlap is unknown.
4. For historical context, use `get_event_market_context` and compatible archived snapshots. Compare only matching index, instrument, expiry and strike coverage. Historical association is not causal evidence.
5. Compare actual, forecast, previous and revised previous values only when the provider actually supplied them; do not infer missing values.
6. Report source name, original URL, source timestamp and verification state. Treat GDELT and aggregator reports as source-attributed discovery, not independent verification.
7. Separate `SOURCED_FACT`, `CALCULATED_METRIC` and `AI_INTERPRETATION`. Event context must not alter deterministic `CALL_BIAS`, `PUT_BIAS` or `NO_CLEAR_EDGE` scoring.

If an MCP tool or source is unavailable, state that limitation rather than inventing event coverage.
