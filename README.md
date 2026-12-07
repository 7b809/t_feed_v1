# OPC Watcher

A native NIFTY option-chain watcher. The project collects Upstox market data,
builds a compact snapshot, detects quiet/changed market ticks, and optionally
runs the Antigravity CLI for analysis.

## Architecture

- services/option_chain_service.py: all Upstox HTTP/SDK operations (LTP,
  contract expiries, option chain and strike filtering).
- core/token_service.py: reads the current access token from MongoDB on each
  collection cycle; it does not cache a token at module import time.
- core/mongo_client.py: shared MongoDB client lifecycle.
- core/logger.py: console logging, a combined rotating log, and per-module
  rotating text logs.
- adapter.py: converts the raw API response into a compact analysis snapshot,
  selects scenario contracts and builds premium estimates from current Greeks.
- option_pricing.py: application-side indicative Delta-Gamma premium projection
  with source-data validation and a six-point confidence score.
- runner.py: interval scheduling, persistence and analysis orchestration.
- agy_analyzer.py: invokes the external agy executable and validates its
  concise or detailed response.

The watcher no longer imports or changes directory into an external
instrument-isolation project.

## Configuration

1. Create a local .env from .env.example.
2. Populate all five required MongoDB/token settings in .env. The project
   intentionally does not embed the database name, collection name, document
   identifier, token-field name, MongoDB URI or access token in Python source.
3. Ensure the configured MongoDB document contains a non-empty access-token
   field.
4. Install dependencies with pip install -r requirements.txt.
5. Ensure the agy command is installed and available on PATH if AI analysis
   is required.

Do not commit .env, MongoDB credentials or Upstox tokens.

## Run

Run one collection/analysis cycle:

    python main.py --once

Force Antigravity analysis even when the market tick is quiet:

    python main.py --once --force-agy

Run continuously during the configured market window:

    python main.py

Run one direct AGY test with a concise final analysis:

    python main.py --agy-test

Run one direct AGY test with the full analysis and supporting option-chain data:

    python main.py --agy-test --verbose

Add --verbose to --once or the continuous watcher to request detailed AGY
analysis. Verbose mode always requests a fresh analysis, even when the current
market tick would otherwise reuse the previous result.

## Response modes

- Default: quick-read final analysis in simple English, including scenario
  contract side, strike, expiry, actual current option LTP, indicative
  projected LTP, premium change, confidence score (for example 5/6) and
  confidence label.
- Verbose: detailed analysis, supporting observations, available OI/IV/Greek
  context, score criteria, scenario calculation components and the complete
  source snapshot.
- Both modes use the same source-generated scenario calculations. AGY supplies
  the market/OI explanation; the application attaches the numerical option
  prices and confidence score from the snapshot, so AGY cannot invent or alter
  them.
- Scenario contracts are selected from the collected chain: PE for downside
  NIFTY scenarios and CE for upside scenarios, using the strike nearest to the
  scenario's NIFTY level.
- Premium estimate uses current LTP + Delta × underlying move + 0.5 × Gamma ×
  underlying move squared. Theta is deliberately excluded because the
  Upstox option-chain API documentation describes what Theta measures but does
  not specify its time unit. Do not apply a daily or per-minute Theta factor
  until Upstox confirms that convention.
- Upstox documents Delta as option-premium sensitivity to underlying movement
  and Gamma as the rate of change of Delta. Its public option-chain schema
  does not explicitly state numerical unit conventions for the Greeks. The
  application therefore validates basic numeric ranges and applies a
  conservative sanity score; this does not prove the vendor's calculation
  conventions or guarantee projection accuracy.
- IV is used as a confidence/data-quality input only, not to reprice the
  option. No volatility shock is modeled.
- The confidence score is out of 6:
  1. valid positive current option LTP;
  2. Delta within -1 to +1;
  3. Gamma within the configured sanity range 0 to 0.1;
  4. valid IV present in the expected decimal range (0, 5];
  5. valid two-sided bid/ask quote with spread no wider than 10% of mid;
  6. projected change within +/-50% and Gamma contribution not larger than
     both current LTP and Delta contribution.
- Confidence labels: 0-2/6 Low, 3-4/6 Medium, 5-6/6 High. The score measures
  input and model sanity only; it is not a statistical probability of profit
  or a backtested accuracy rating.
- If required LTP/Delta/Gamma inputs are missing or invalid, or the calculated
  premium is not positive, the projection is marked unavailable. Unavailable
  projections receive 0/6 and Low confidence.
- Limitations reported with each scenario include constant IV/Greeks, no
  volatility shock, excluded Theta, no execution-cost model and no guarantee
  that the estimate can be traded at the displayed value.
- Both modes use the same market-data collection and snapshot-building flow.
  No Upstox API integration or MongoDB token retrieval behavior is changed.

## Runtime output

- data/latest_record.json: latest watcher record.
- data/history_YYYY-MM-DD.jsonl: append-only daily history.
- logs/opc_watcher.log: combined rotating log.
- logs/logs_text/: per-module rotating text logs.

Runtime data and logs are excluded from Git.

## Command reference

- python main.py — run the existing continuous watcher.
- python main.py --verbose — run the continuous watcher with detailed AGY
  analysis.
- python main.py --once — run one normal collection/analysis cycle and save
  the watcher record.
- python main.py --once --force-agy — force AGY analysis even on a quiet tick.
- python main.py --once --verbose — run one cycle with detailed analysis.
- python main.py --agy-test — run AGY once and print concise analysis with
  application-generated scenario premium details; do not save watcher history.
- python main.py --agy-test --verbose — print the complete analysis and
  source snapshot; do not save watcher history.
