# OPC Option Chain Streaming Service

Multi-index option-chain collection and analysis with a continuously running background engine and authenticated JSON-only WebSocket feeds.

## Architecture

- \`services/option_chain_service.py\`: Upstox expiries, LTP and option-chain calls.
- \`core/token_service.py\`: reads the current Upstox token from MongoDB on each collection cycle.
- \`core/mongo_client.py\`: shared MongoDB client.
- \`adapter.py\`: index-aware OI snapshot and Delta-Gamma premium estimates.
- \`option_pricing.py\`: indicative premium projection and input-quality checks.
- \`runner.py\`: per-index processing and isolated persistence.
- \`background_engine.py\`: sequentially processes configured indices without requiring WebSocket clients.
- \`streaming.py\`: per-index latest-batch cache and subscriber fanout.
- \`api.py\`: FastAPI health and WebSocket endpoints.
- \`agy_analyzer.py\`: AGY analysis and response validation.
- \`core/logger.py\`: console, per-module and combined rotating logs.

The WebSocket application must run with one Uvicorn worker because stream state is in-process. Use a shared broker before deploying multiple workers or API instances.

## Configuration

Copy \`.env.example\` to \`.env\` and populate \`MONGO_URI\`, \`MONGO_DATABASE\`, \`APP_TOKENS_COLLECTION\`, \`TOKEN_DOC_ID\`, and \`TOKEN_FIELD\`.

Configure index-to-Upstox instrument mappings using a JSON object:

\`\`\`env
INDEX_INSTRUMENT_KEYS={"NIFTY":"NSE_INDEX|Nifty 50","SENSEX":"BSE_INDEX|SENSEX"}
\`\`\`

This is an example only. Add the exact instrument keys supported by the connected Upstox account. The project does not hardcode an index catalogue.

Set a dedicated long random \`WS_API_TOKEN\`. Never use the Upstox access token as the client-facing WebSocket key. Upstox credentials remain server-side and are retrieved through the existing MongoDB token service.

- \`OPTION_CHAIN_BACKGROUND_ENABLED=true\`
- \`OPTION_CHAIN_INTERVAL_SECONDS=30\`
- \`WS_HEARTBEAT_INTERVAL_SECONDS=15\`
- \`WS_CLIENT_TIMEOUT_SECONDS=60\` (maximum permitted WebSocket send duration)

Use HTTPS/WSS in production. Uvicorn access logging is disabled by the startup script to avoid logging query-string API keys. Configure reverse-proxy access logs to use the URI path rather than the full request line.

## Ubuntu startup

The service identity is \`opc_option_chain_stream\`, PID file \`opc_option_chain_stream.pid\`, and default port \`8003\`.

\`\`\`bash
bash start.sh
bash stop.sh
\`\`\`

The startup script creates \`myenv\` when absent and installs \`requirements.txt\`. Configure \`API_PORT\` and \`API_HOST\` in \`.env\` or the process environment. Health endpoint: \`GET /health\`.

## Automated update and deployment

Run the complete deployment workflow with one command from the project directory:

```bash
python3 update_project.py
```

The updater fetches the selected remote branch first, archives existing logs without deleting the originals, stops only the process identified by this service's dedicated PID file and Uvicorn command, then hard-resets tracked files to the exact fetched commit. This intentionally discards tracked local edits so deployment is not blocked by local changes such as script permission modes. It then creates `myenv` if needed, installs `requirements.txt`, starts the updated service, and waits for `/health` to return HTTP 200.

If fetching fails after stopping the service, the updater attempts to restart the existing revision. If dependency installation, startup, or health verification fails after the reset, it attempts to reset tracked code to the previously deployed commit, reinstall its dependencies, and restart it. A failed deployment always exits with a non-zero status.

Safety guarantees:
- `.env` is explicitly backed up and restored around the hard reset, even if it was accidentally committed/tracked.
- No `git clean` is executed; untracked and ignored files are not removed.
- Tracked local modifications are intentionally discarded by the hard reset. Do not keep runtime data or local-only configuration in tracked files; keep those files ignored or otherwise backed up.
- Existing logs are archived under `meta_data/` and the original `logs/` directory is retained.
- `start.sh` and `stop.sh` are run through `bash`, so the updater does not modify their executable permission bits.
- Only this project's `opc_option_chain_stream.pid` process matching `uvicorn api:app` is stopped; ports 8001 and 8002 are not targeted.
- No Telegram notifications are sent.

Optional overrides:

```bash
GIT_REMOTE=origin GIT_BRANCH=opc_watcher_v1 python3 update_project.py
UPDATE_HEALTH_ATTEMPTS=40 UPDATE_HEALTH_INTERVAL_SECONDS=1 python3 update_project.py
```

The current checked-out branch is used by default. Set `GIT_BRANCH` when the deployment branch should be explicitly fixed.

## WebSocket

Connect to:

\`\`\`
wss://YOUR_HOST/ws/option-chain/NIFTY?api_key=YOUR_WS_API_TOKEN
\`\`\`

Use any configured index name in the path, such as \`SENSEX\`. Each connection receives only that index.

All server-originated WebSocket frames are JSON:
- \`connection\`: authenticated subscription established.
- \`option_chain_update\`: completed batch with spot, expiry, full compact market snapshot and validated analysis.
- \`heartbeat\`: server liveness message at the configured interval.
- \`error\`: authentication, unsupported-index or processing failure.

Each update includes \`batch_id\`, per-index \`sequence\`, \`timestamp\`, \`index\`, and \`status\`. The latest cached batch is queued immediately after subscription, followed by future batches. Bounded queues prevent slow clients from blocking the background processor; old queued updates are dropped when necessary. Clients do not need to send application messages. Disconnected and stalled clients are cleaned up.

## Background behavior

The background engine starts with the API and runs independently of connected clients. It processes configured indices sequentially to avoid overlapping cycles and to respect serialized AGY invocation. If a cycle takes longer than the configured interval, the next cycle begins after it finishes. The market-hours gate pauses collection outside the session, while WebSocket heartbeats continue.

A failure for one index is logged and published as a JSON error event; it does not stop other indices or disconnect healthy clients.

## Existing CLI commands

Existing one-shot and legacy NIFTY commands remain:
\`\`\`bash
python main.py --once
python main.py --once --force-agy
python main.py --agy-test
python main.py --agy-test --verbose
python main.py
\`\`\`

Use \`./start.sh\` for the new multi-index streaming service.

## Logs and runtime data

- \`logs/opc_watcher.log\`: combined rotating project log.
- \`logs/<module>.log\`: per-module rotating logs.
- \`logs_text/opc_watcher.txt\` and \`logs_text/<module>.txt\`: text mirrors.
- \`data/latest_record.json\`: existing NIFTY latest record.
- \`data/latest_record_<index>.json\`: other index latest records.
- \`data/history_*.jsonl\`: per-index daily history.

Do not commit \`.env\`, logs, PID files or runtime data.
