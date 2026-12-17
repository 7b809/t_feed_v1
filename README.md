# Real-Time Trading Signal

FastAPI application for Pivot Levels, Supertrend and XM-TradeEdgePro.

## Upstox instrument master

The application downloads the official Upstox compressed master from
`INSTRUMENT_MASTER_URL`, decompresses it, and groups records under:

`data/instrument_keys/EXCHANGE/UNDERLYING_TYPE/SYMBOL/EXPIRY/INSTRUMENT_TYPE.json`

Each grouped JSON file contains an array of Upstox instrument records. The
in-memory `InstrumentStore` recursively loads these files and resolves
`instrument_key` values for existing Supertrend and XM-TradeEdgePro WebSocket
subscriptions.

A refresh downloads and validates a staging tree before publication. The
previous catalog remains available until the new directory is loaded into the
shared in-memory store; failed publication or reload restores the old catalog.
Temporary gzip and master JSON files are removed after grouping.

Startup refresh is controlled by `REFRESH_ON_STARTUP`. Weekday refresh time
is controlled by `SCHEDULE_HOUR`, `SCHEDULE_MINUTE`, and
`SCHEDULE_TIMEZONE`. Manual refresh endpoints:

- `GET /api/v1/jobs/instrument-master/status`
- `POST /api/v1/jobs/instrument-master/hard-refresh`

Set `API_KEY` to require an `X-API-Key` header for manual refresh.

MongoDB is optional and used only for Pivot Levels project-info persistence.
It is not used for instrument downloads. Telegram notifications reuse the
existing `TELEGRAM_ENABLED`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID`
settings.

## Run locally

```bash
python -m venv myenv
source myenv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## Active services

- Pivot Levels — daily levels from the first completed 09:15–09:16 IST candle.
- Supertrend — independent confirmed-signal feeds for configured intervals.
- XM-TradeEdgePro — single- and multi-instrument confirmed signal feeds.

Existing Supertrend and XM-TradeEdgePro REST/WebSocket endpoints are unchanged.

## Tests

```bash
python -m pytest -q
```


## Runtime data layout

All runtime-generated application data is rooted under `data/`:

```text
data/
├── instrument_keys/       # Upstox grouped instrument master
├── pivot_levels/
│   └── index/<index>/levels.json
├── supertrend/
│   ├── index/<index>/supertrend*.json
│   └── option_chain/nifty/YYYYMMDD/<contract>.json
└── xm_tradeedgepro/
    ├── index/<index>/xm_tradeedgepro.json
    └── option_chain/nifty/YYYYMMDD/<contract>.json
```

The four canonical indexes (NIFTY, BANKNIFTY, MIDCPNIFTY and SENSEX) are
warmed by XM-TradeEdgePro at application startup and their daily signals and
state are atomically persisted in their own index folders. Other
XM-TradeEdgePro instruments are persisted under
`data/xm_tradeedgepro/instruments/`.

The state roots are independently configurable through `PIVOT_LEVELS_DIR`,
`SUPERTREND_STATE_DIR`, and `XM_TRADEEDGEPRO_STATE_DIR`. The instrument
catalog remains configured through `INSTRUMENTS_DIR`.

On first startup after this update, legacy Pivot Levels and Supertrend JSON
files under the former `storage/` tree are copied into their new locations.
A destination file is replaced only when the legacy source has a strictly
newer modification time. Legacy files are deliberately retained as a rollback
backup; the application no longer writes new state there.


## NSE NIFTY 09:15 reference-candle option chain

On weekdays, the option-chain job runs at 09:17:10 Asia/Kolkata. It fetches
Upstox one-minute candles for the fixed reference instrument
`NSE_INDEX|Nifty 50` and selects only the candle starting at 09:15 IST
(09:15:00-09:16:00). The candle must belong to the current trading date, be
fully completed, pass the configured NSE market-session validation, and have
a positive close. The job does not substitute a later candle, an older candle,
or previous-day data. It selects the nearest unexpired NSE_FO NIFTY CE/PE
expiry and retains 50-point strikes within the configured range around this
09:15 NIFTY candle close.

The first fetch is delayed until 09:17:10 to allow Upstox to expose the
completed candle. If it is not yet available, the service retries at the
configured interval for the configured retry window. If still unavailable,
initialization remains `pending`; the regular option-chain scheduler retries
initialization on its next tick rather than permanently skipping the day.

Selected contracts are written beneath
`data/xm_tradeedgepro/option_chain/nifty/YYYYMMDD/`. Each filename is derived
from the instrument record's `trading_symbol` after filesystem-safe
normalization (for example, `NIFTY 25600 PE 22 DEC 26` becomes
`NIFTY_25600_PE_22_DEC_26.json`). Each XM-TradeEdgePro contract JSON contains
only the date, instrument metadata, and today's XM-TradeEdgePro signals. It
does not contain candles, Supertrend data, or calculation/warm-up state.
`meta_data.json` remains a separate daily job summary containing the reference
candle, strike range, nearest expiry, filtering counts, processing results and
errors.

Supertrend option signals are persisted separately, using the same contract
filenames, beneath
`data/supertrend/option_chain/nifty/YYYYMMDD/`. Each Supertrend contract JSON
contains only the date, instrument metadata, and today's confirmed Supertrend
signals for the 1-minute and 15-minute intervals. This keeps option
XM-TradeEdgePro and Supertrend signal histories independent.

Historical 1-minute and 15-minute candles remain calculation-only warm-up
data and are not persisted in either indicator contract file. The scheduler
refreshes both indicator snapshots during market hours so newly confirmed
signals are written to their respective folders.

Configure with `OPTION_CHAIN_ENABLED`,
`OPTION_CHAIN_RANGE_POINTS`,
`OPTION_CHAIN_MAX_WORKERS`, `OPTION_CHAIN_POLL_SECONDS`, `OPTION_CHAIN_REFERENCE_CANDLE_HOUR/MINUTE`, `OPTION_CHAIN_SELECTION_HOUR/MINUTE/SECOND`, `OPTION_CHAIN_REFERENCE_RETRY_WINDOW_SECONDS`, and `OPTION_CHAIN_REFERENCE_RETRY_INTERVAL_SECONDS`. Defaults are 09:15 candle start, 09:17:10 fetch, 60-second retry window, and 5-second retry interval.


## Central market-session configuration (mandatory)

The exchange session is centrally configured at the very end of `.env.example`:
`MARKET_TIMEZONE=Asia/Kolkata`, `MARKET_START_TIME=09:15`, and
`MARKET_END_TIME=15:30`. All market-data tasks must use
`app.utils.time_utils` (`is_market_open`, `is_market_candle`,
`market_session`) rather than introducing local time constants.

The configured start is inclusive and the end is exclusive for polling. A
candle is accepted only if its complete interval fits inside the session.
Pivot Levels, Supertrend, XM-TradeEdgePro and NIFTY option-chain selection and
refresh now share these rules. The instrument-master refresh intentionally
remains pre-open because it updates the catalog, not live market data. NIFTY
option-chain selection runs at 09:17:10 IST and uses the exact completed
09:15-09:16 NIFTY 50 candle.


## Daily MEGA data backup

The optional MEGA backup job is integrated into the application scheduler. By
default it runs Monday-Friday at 16:05 Asia/Kolkata and uploads a date-keyed
archive such as `20261217_data.zip` into the MEGA account's `ema_project/`
folder. Configure `MEGA_EMAIL` and `MEGA_PASSWORD` in the private server
`.env`; never commit these credentials. The required client dependency is
`mega-sdk>=0.1.1`.

The archive includes eligible files under `data/` but excludes the complete
`data/instrument_keys/` directory. The source directory is not deleted or
modified by the backup job. ZIP integrity is checked before upload and a
SHA-256 checksum is recorded. The remote upload is verified by a newly
appearing MEGA file node with the expected name and size before retention is
applied. The newest ten date-keyed archives are retained; old archive deletion
is attempted only after successful upload verification. Local staging ZIPs
are removed after processing. A process-local lock prevents overlapping
scheduled/manual executions.

Configure the feature with `MEGA_BACKUP_ENABLED`, `MEGA_BACKUP_FOLDER`,
`MEGA_BACKUP_STAGING_DIR`, `MEGA_BACKUP_HOUR`,
`MEGA_BACKUP_MINUTE`, `MEGA_BACKUP_WEEKDAYS`, and
`MEGA_BACKUP_RETENTION`. The schedule timezone follows
`SCHEDULE_TIMEZONE` (default `Asia/Kolkata`). Backup status records are
stored in MongoDB collection `daily_data_backup_state` in the configured
`MONGO_DATABASE`; MongoDB must be configured for persistent history.
Telegram success/failure notifications use the existing Telegram settings.

Endpoints:

- `GET /api/v1/backups/mega/status` — effective configuration and next run.
- `GET /api/v1/backups/mega/history?limit=30` — persisted MongoDB history.
- `POST /api/v1/backups/mega/run` — trigger a manual backup; requires
  `X-API-Key` when `API_KEY` is configured.

If MEGA credentials are missing, the app still starts normally and the MEGA
job is not registered. Set credentials and restart the app to enable it.
