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
│   └── index/<index>/supertrend*.json
└── xm_tradeedgepro/
    └── index/<index>/xm_tradeedgepro.json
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
