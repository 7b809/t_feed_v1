# OPC Watcher

A native NIFTY option-chain watcher. The project collects Upstox market data,
builds a compact snapshot, detects quiet/changed market ticks, and optionally
runs the Antigravity CLI for analysis.

## Architecture

- `services/option_chain_service.py`: all Upstox HTTP/SDK operations (LTP,
  contract expiries, option chain and strike filtering).
- `core/token_service.py`: reads the current access token from MongoDB on each
  collection cycle; it does not cache a token at module import time.
- `core/mongo_client.py`: shared MongoDB client lifecycle.
- `core/logger.py`: console logging, a combined rotating log, and per-module
  rotating text logs.
- `adapter.py`: converts the raw API response into a compact analysis snapshot
  and detects market changes. It contains no Upstox API calls.
- `runner.py`: interval scheduling, persistence and analysis orchestration.
- `agy_analyzer.py`: invokes the external `agy` executable.

The watcher no longer imports or changes directory into an external
instrument-isolation project.

## Configuration

1. Create a local `.env` from `.env.example`.
2. Populate all five required MongoDB/token settings in `.env`. The project
   intentionally does not embed the database name, collection name, document
   identifier, token-field name, MongoDB URI or access token in Python source.
3. Ensure the configured MongoDB document contains a non-empty access-token
   field.
4. Install dependencies with `pip install -r requirements.txt`.
5. Ensure the `agy` command is installed and available on PATH if AI analysis
   is required.

Do not commit `.env`, MongoDB credentials or Upstox tokens.

## Run

Run one collection/analysis cycle:

```bash
python main.py --once
```

Force Antigravity analysis even when the market tick is quiet:

```bash
python main.py --once --force-agy
```

Run continuously during the configured market window:

```bash
python main.py
```

## Runtime output

- `data/latest_record.json`: latest watcher record.
- `data/history_YYYY-MM-DD.jsonl`: append-only daily history.
- `logs/opc_watcher.log`: combined rotating log.
- `logs/logs_text/`: per-module rotating logs.

Runtime data and logs are excluded from Git.
