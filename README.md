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


## GIFT NIFTY anchored NIFTY option chain

On weekdays, the scheduled 09:00 IST instrument-master refresh runs first,
followed by NIFTY option selection. The job reads the latest completed
one-minute candle for `GLOBAL_INDEX|SGX NIFTY`, selects the nearest unexpired
NSE_FO NIFTY CE/PE expiry, and retains 50-point strikes within the configured
range around the GIFT NIFTY close.

Selected contracts are written beneath
`data/xm_tradeedgepro/option_chain/nifty/YYYYMMDD/`. Each filename is derived
from the instrument record's `trading_symbol` after filesystem-safe
normalization (for example, `NIFTY 27350 CE 22 DEC 26` becomes
`NIFTY_27350_CE_22_DEC_26.json`). The original instrument metadata remains
inside the JSON. `meta_data.json` records the reference candle, strike range,
nearest expiry, filtering counts, warm-up counts, processing results and errors.

Historical 1-minute and 15-minute candles are calculation-only warm-up data.
Only today's confirmed candles and today's Supertrend (1m/15m) and
XM-TradeEdgePro (1m) signals are persisted in each daily contract file. The
scheduler refreshes today's data during market hours; the 09:00 selection can
therefore create files before NIFTY options begin trading, and subsequent
refreshes populate today's candles as they become available.

Configure with `OPTION_CHAIN_ENABLED`,
`OPTION_CHAIN_REFERENCE_INSTRUMENT_KEY`, `OPTION_CHAIN_RANGE_POINTS`,
`OPTION_CHAIN_MAX_WORKERS`, and `OPTION_CHAIN_POLL_SECONDS`.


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
option-chain selection runs one minute after market open to allow the first
completed one-minute reference candle to become available.
