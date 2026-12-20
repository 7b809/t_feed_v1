# Consumer Agent

FastAPI-based NIFTY option isolation, market-data collection and WebSocket feed consumer.

## Run locally (Windows)

1. Open the repository folder in VS Code.
2. Create/activate the project environment: \`python -m venv myenv\`.
3. Run \`run.bat\` (it installs \`requirements.txt\` and starts Uvicorn).
4. Configure a local \`.env\` from \`.env.example\`.

VS Code prefers \`myenv/Scripts/python.exe\` on Windows. On Linux, select \`myenv/bin/python\`. Open the repository root as the workspace for correct Pylance import resolution.

## Runtime data

The application writes persistent operational state to \`storage/\`:
- \`storage/isolated/instruments_data.json\` — current trading-day isolation snapshot.
- \`storage/isolated/candles_data/\` — per-instrument completed-minute OHLC records.
- \`storage/websockets_feed/\` — per-symbol WebSocket feed records.

Normal startup and project updates must not clear this directory.

## Intraday startup recovery and backfill

When the application starts on a weekday after 09:00 IST, it checks the current trading date's persisted workflow state and runs only missing stages in order: readiness, NIFTY OHLC/strike calculation (after 09:16:10), and option isolation/feed startup (after 09:18:10). Existing successful stages are reused rather than intentionally repeated. A readiness failure blocks the dependent market-data stages.

During a mid-session startup where the 09:16 strike stage was missed, the application reconstructs its input from the completed 09:15 NIFTY one-minute candle close returned by Upstox History V3 and records that price source. This is the closest reproducible minute-history value; the exact 09:16:10 live tick cannot be reconstructed from one-minute candles. After today's option isolation is available, the application uses Upstox History V3 one-minute intraday candles to backfill completed candles from market open through the latest completed minute for NIFTY and the selected CE/PE instruments. Candle records are deduplicated by candle-end timestamp, so restart recovery does not create duplicate minute entries. The regular minute quote collector continues at second 10, and the regular isolation job also performs the history backfill once after isolation completes.

This is a same-day intraday backfill; it does not recreate WebSocket messages or historical feed events from the period when the process was offline.

## Daily MEGA backup

The application can create a daily ZIP backup of the entire \`storage/\` directory and upload it to MEGA. Default schedule: Monday-Friday at **16:05 Asia/Kolkata**.

Configure these in the private server \`.env\`:

\`\`\`dotenv
MEGA_ENABLED=true
MEGA_EMAIL=
MEGA_PASSWORD=
MEGA_BACKUP_ROOT=consumer_agent_app
\`\`\`

Optional schedule/retention settings:
- \`MEGA_BACKUP_HOUR=16\`
- \`MEGA_BACKUP_MINUTE=5\`
- \`MEGA_BACKUP_WEEKDAYS=mon-fri\`
- \`MEGA_BACKUP_RETENTION=10\`
- \`MEGA_BACKUP_STAGING_DIR=backups/mega\`

Archives are named \`YYYYMMDD_storage.zip\` and stored under MEGA folder \`consumer_agent_app/\`. ZIP includes the complete storage tree, skips symbolic links and \`.tmp\` files, adds a manifest, and is integrity-tested before upload. SHA-256 is calculated. Old dated archives are removed only after the new upload is verified; latest 10 are retained by default. Temporary local ZIPs are removed after each attempt. Backup creation does not intentionally modify or delete source storage files.

If MEGA is enabled but credentials are empty, the app still starts and logs a warning; the backup job is not registered. If Telegram credentials are configured, backup start/success/failure notifications are sent. Install dependency \`mega-sdk>=0.1.1\` through requirements.txt.

## Run tests

\`\`\`bash
python -m pip install -r requirements.txt
python -m pytest -q
\`\`\`

## Trading schedule

The scheduler uses \`TIMEZONE=Asia/Kolkata\`: weekday readiness at 09:00, NIFTY OHLC at 09:16:10, option isolation at 09:18:10, then completed-minute OHLC collection at second 10 each minute while within the configured market window. The collector requires today's isolation snapshot.

## Configuration

Copy \`.env.example\` to \`.env\` and provide MongoDB, Upstox, Telegram and MEGA settings as needed. Never commit secrets.

## TradingView webhook ingestion

All supported TradingView alerts use **one POST endpoint**:

\`\`\`text
POST /api/webhooks/tradingview
\`\`\`

The receiver identifies the event from the JSON body: \`webhook_type=supertrend_webhook\`, \`webhook_type=xm_levels_webhook\`, or the legacy exit shape (\`exit: true\`, \`tagid\`, \`eventid\`, \`target\`). It preserves the complete original payload and adds normalized fields. The Pine Script's \`tag_id\`/\`tagid\` correlates the Supertrend, XM Levels and exit events into one signal record.

Configure an optional shared secret in the server \`.env\`:

\`\`\`dotenv
TRADINGVIEW_WEBHOOK_SECRET=replace-with-a-long-random-secret
\`\`\`

When configured, set the TradingView alert webhook URL to \`https://YOUR_HOST/api/webhooks/tradingview?secret=replace-with-a-long-random-secret\`. TradingView's webhook URL supports this query-string approach; the receiver also accepts \`X-Webhook-Secret\` for clients that can send custom headers. Leave the setting blank only when the endpoint is intentionally exposed without shared-secret authentication.

Successful events are stored in MongoDB collection **\`webhook_events\`**, one document per date (\`_id=YYYY-MM-DD\`). The document's \`signals\` object is keyed by \`tag_id\`; each signal has an append-only \`events\` array, so all three event types share the same signal group. Local JSON mirrors this structure at \`storage/tradingview_webhooks/YYYY-MM-DD.json\`.

Unrecognized or invalid payloads are not discarded. They are stored in MongoDB collection **\`webhook_unprocessed_events\`**, also one document per date with an append-only \`events\` array, and in \`storage/tradingview_webhooks/unprocessed/YYYY-MM-DD.json\`. Such requests receive HTTP 202 after quarantine persistence. Successfully processed requests receive HTTP 200. A storage failure returns HTTP 503; local persistence is attempted before MongoDB so the payload remains available for recovery if MongoDB is temporarily unavailable.

Event fingerprints make retries idempotent. Date selection uses \`meta.date\` first, then the date encoded in the Pine Script tag (\`yyyyMMdd-...\`), then the current \`TIMEZONE\` date. Runtime webhook archives are excluded from Git.
