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

---

## WebSocket API guide — Supertrend and XM-TradeEdgePro

This section documents the WebSocket connection URLs, subscription behavior, initial
messages, and live event payloads for index and option instruments. The examples use
port `8002`; replace the host with the deployed API hostname when connecting remotely.

### 1. Get the instrument keys before connecting

Use the instrument catalog to retrieve the supported main-index descriptors:

```http
GET http://localhost:8002/api/v1/market-data/websocket-instruments?type=index
```

To retrieve the option contracts currently prepared for NIFTY:

```http
GET http://localhost:8002/api/v1/market-data/websocket-instruments?index=NIFTY&type=options
```

The response contains descriptors with exactly these fields:

```json
{
  "instrument_key": "NSE_FO|58484",
  "trading_symbol": "NIFTY 24550 CE 22 DEC 26"
}
```

Use the returned `instrument_key` in the WebSocket URL. Do not construct an Upstox
instrument key from a trading symbol.

**ATM option selection:** the options catalog returns the contracts selected by the
configured option-chain job; it does not itself label a contract as ATM. To connect
to an ATM CE or PE, determine the current underlying spot/ATM strike in your client,
choose the matching strike and option side from the returned option descriptors,
then use that descriptor's `instrument_key`. The current scheduled persisted
option-chain catalog is NIFTY-only. Other underlyings require their option-chain
generation to be configured before their option descriptors can be returned.

### 2. Supertrend WebSocket

Supertrend supports index and direct option-instrument subscriptions. The interval
is part of the URL. Supported interval values are `1m`, `2m`, `3m`, `5m`,
`10m`, `15m`, and `30m`; the configured `SUPERTREND_INTERVALS` must include
`1m`.

#### Index connection URLs

Connect to a main index by its canonical name:

| Index | 1-minute WebSocket URL |
|---|---|
| NIFTY | `ws://localhost:8002/ws/supertrend/interval/1m/index/NIFTY` |
| BANKNIFTY | `ws://localhost:8002/ws/supertrend/interval/1m/index/BANKNIFTY` |
| MIDCPNIFTY | `ws://localhost:8002/ws/supertrend/interval/1m/index/MIDCPNIFTY` |
| SENSEX | `ws://localhost:8002/ws/supertrend/interval/1m/index/SENSEX` |

Change `1m` to another configured interval to receive that interval's feed.
For example:

```text
ws://localhost:8002/ws/supertrend/interval/5m/index/NIFTY
```

#### Option-instrument connection URL

Use the `instrument_key` returned by the option catalog. For example, for
`NSE_FO|58484`:

```text
ws://localhost:8002/ws/supertrend/interval/1m/NSE_FO%7C58484
```

The same URL pattern works for any supported direct instrument key. The legacy
`/ws/supertrend/{instrument_key}` route is retained as a 1-minute connection:

```text
ws://localhost:8002/ws/supertrend/NSE_FO%7C58484
```

#### What Supertrend sends after connection

No subscription JSON is required. The server resolves and subscribes the instrument
and interval from the URL. A successful connection sends:

1. `connection_ack` — confirms the instrument, indicator, interval, and today's
   IST date.
2. `snapshot` — the current snapshot when a runtime snapshot is available. It
   includes the instrument metadata, Supertrend parameters, current trend/state,
   latest completed candle information, and today's confirmed signals.
3. `supertrend_signal` — emitted when a new confirmed signal is generated.
4. `heartbeat` — periodic state updates containing the current trend, Supertrend
   value, ATR, latest completed candle timestamp/close, cycle number, and today's
   signal count.

Example connection acknowledgement:

```json
{
  "event": "connection_ack",
  "status": "connected",
  "instrument_key": "NSE_FO|58484",
  "indicator": "supertrend",
  "interval": "1m",
  "data_scope": "today_only",
  "today_ist_date": "2026-12-17"
}
```

Example live signal envelope (signal-specific fields are included in addition to
these common fields):

```json
{
  "event": "supertrend_signal",
  "indicator": "supertrend",
  "instrument_key": "NSE_FO|58484",
  "interval": "1m",
  "trading_symbol": "NIFTY 24550 CE 22 DEC 26",
  "confirmed": true,
  "data_scope": "today_only",
  "today_ist_date": "2026-12-17"
}
```

The signal object also carries the calculator's signal direction, confirmation
timestamp, Supertrend/reference values, and any configured stop-loss/reference
metadata. Exact signal fields can evolve with the calculator output.

### 3. XM-TradeEdgePro WebSocket

XM-TradeEdgePro provides a single-instrument connection and a multi-instrument
multiplexed connection. Both use direct Upstox instrument keys.

#### Single-instrument URL — index or option

```text
ws://localhost:8002/ws/xm-tradeedgepro/NSE_INDEX%7CNifty%2050
```

For an option contract, replace the path with the URL-encoded key from the
instrument catalog. Example:

```text
ws://localhost:8002/ws/xm-tradeedgepro/NSE_FO%7C58484
```

On a successful single-instrument connection, the server sends:

1. `connection_ack` with status `connecting` while it prepares today's feed.
2. `snapshot` containing today's existing XM-TradeEdgePro signals and current
   strategy state, when a snapshot is available.
3. `feed_ready` with status `connected` after subscription initialization.
4. `signal` messages for newly confirmed XM-TradeEdgePro signals.

Example acknowledgement:

```json
{
  "event": "connection_ack",
  "status": "connecting",
  "indicator": "xm_tradeedgepro",
  "instrument": "NSE_FO|58484",
  "data_scope": "today_only"
}
```

The snapshot includes `instrument`, `contract`, `expiry`, `today_ist_date`,
`signal_count`, `today_signal_count`, `signals`, and `state`. Each signal
contains fields such as `signal` (BUY/SELL), `side` (LONG/SHORT), `trade_id`,
`signal_no`, `timestamp_iso`, `price`, `entry`, `initial_sl`, `tp1`,
`tp2`, `tp3`, `rsi`, `ema150`, `ema250`, `hma55`, `macd_histogram`,
`adx`, and `trend`.

Example live signal envelope:

```json
{
  "event": "signal",
  "indicator": "xm_tradeedgepro",
  "instrument": "NSE_FO|58484",
  "signal": "BUY",
  "side": "LONG",
  "trade_id": "example-trade-id",
  "timestamp_iso": "2026-12-17T10:30:00+05:30",
  "entry": 250.0,
  "initial_sl": 235.0,
  "tp1": 265.0,
  "tp2": 280.0,
  "tp3": 295.0
}
```

The numeric values above are illustrative only, not live market data.

#### Multi-instrument URL — subscribe to multiple ATM/option contracts

Use one socket for multiple index and option instruments:

```text
ws://localhost:8002/ws/xm-tradeedgepro/multi
```

The server first sends a `connection_ack` with `mode: multi_instrument`
and `max_instruments`. Then send a JSON subscribe message containing the
instrument descriptors obtained from the catalog:

```json
{
  "action": "subscribe",
  "instruments": [
    {
      "instrument_key": "NSE_FO|58484",
      "trading_symbol": "NIFTY 24550 CE 22 DEC 26"
    },
    {
      "instrument_key": "NSE_FO|58485",
      "trading_symbol": "NIFTY 24550 PE 22 DEC 26"
    }
  ]
}
```

For every successfully initialized instrument, the server sends:

- `instrument_snapshot` — that instrument's initial snapshot in the `data`
  property.
- `instrument_ready` — confirms that instrument is connected.
- `signal` — live signal events from the subscribed instrument.
- `subscription_ack` — summarizes the results of the subscribe request.

You can subscribe to additional instruments on the same connection by sending
another `subscribe` message. To remove subscriptions, send:

```json
{
  "action": "unsubscribe",
  "instrument_keys": ["NSE_FO|58484"]
}
```

The server responds with `unsubscription_ack`. A client may send
`{"action":"ping"}`; the server responds with `{"event":"pong"}`.
Invalid JSON or unsupported actions produce `protocol_error` messages.
Per-instrument subscription failures are reported without automatically
discarding other successful instruments. The configured per-connection
instrument limit is enforced.

### 4. JavaScript connection examples

Supertrend (one socket per instrument and interval):

```javascript
const ws = new WebSocket(
  "ws://localhost:8002/ws/supertrend/interval/1m/NSE_FO%7C58484"
);

ws.onmessage = (event) => {
  const message = JSON.parse(event.data);

  switch (message.event) {
    case "connection_ack":
    case "snapshot":
    case "supertrend_signal":
    case "heartbeat":
      console.log("Supertrend:", message);
      break;
    default:
      console.log("Supertrend event:", message);
  }
};

ws.onclose = (event) => console.log("Supertrend closed:", event.code, event.reason);
ws.onerror = (event) => console.error("Supertrend WebSocket error:", event);
```

XM-TradeEdgePro multi-instrument:

```javascript
const ws = new WebSocket("ws://localhost:8002/ws/xm-tradeedgepro/multi");

ws.onopen = () => {
  ws.send(JSON.stringify({
    action: "subscribe",
    instruments: [
      {
        instrument_key: "NSE_FO|58484",
        trading_symbol: "NIFTY 24550 CE 22 DEC 26"
      },
      {
        instrument_key: "NSE_FO|58485",
        trading_symbol: "NIFTY 24550 PE 22 DEC 26"
      }
    ]
  }));
};

ws.onmessage = (event) => {
  const message = JSON.parse(event.data);
  console.log("XM-TradeEdgePro:", message);
};

ws.onerror = (event) => console.error("XM-TradeEdgePro WebSocket error:", event);
ws.onclose = (event) => console.log("XM-TradeEdgePro closed:", event.code, event.reason);
```

For a deployed HTTPS site, use `wss://` instead of `ws://` and replace
`localhost:8002` with the public API hostname.

### 5. Important connection and data behavior

- **Confirmed candles only:** both indicators process completed market candles;
  a signal is not sent as a provisional signal while its candle is still open.
- **Today-only snapshots:** the WebSocket snapshots expose the current IST
  trading day's signal set. The XM-TradeEdgePro strategy may use historical
  warm-up candles internally, but the WebSocket snapshot is scoped to today.
- **Live updates:** Supertrend publishes new confirmed signal events and
  heartbeats. XM-TradeEdgePro publishes newly detected signal events on its
  configured polling cycle.
- **Automatic subscription:** Supertrend and XM-TradeEdgePro single-instrument
  sockets initialize their instrument from the URL. XM-TradeEdgePro multi mode
  requires an explicit JSON `subscribe` message.
- **Disconnect cleanup:** the server unregisters the client socket and releases
  its subscription reference when the connection closes.
- **Instrument validity:** the instrument must exist in the loaded Upstox
  instrument master (or be one of the configured canonical indexes). Invalid
  or unavailable instruments can be rejected during connection initialization.
- **WebSocket transport:** use `ws://` for local HTTP development and
  `wss://` for TLS-enabled deployments.

### 6. Useful status endpoints

- `GET /api/v1/supertrend/status` — Supertrend subscriptions, instruments,
  intervals, and active channels.
- `GET /api/v1/xm-tradeedgepro/status` — XM-TradeEdgePro subscriptions,
  instrument descriptors, client counts, and active channels.
- `GET /api/v1/market-data/websocket-instruments?type=index` — configured
  main-index instrument descriptors.
- `GET /api/v1/market-data/websocket-instruments?index=NIFTY&type=options`
  — currently prepared NIFTY option descriptors.



## WebSocket readiness and pre-market health lifecycle

The Supertrend (all supported intervals), XM-TradeEdgePro single-instrument, and XM-TradeEdgePro multi-instrument WebSockets expose an initial-calculation lifecycle when the socket is opened before the first completed candle of the session.

- A pre-market connection receives `calculation_status` with `status: pending`, `next_calculation_at`, and `seconds_remaining`.
- The server checks the actual indicator runtime. Historical warm-up candles from previous sessions do not count as today's readiness.
- When the first confirmed candle has been calculated, the socket receives `calculation_status` with `status: completed`, followed by the usual snapshot and `feed_ready` (or `instrument_ready`) event.
- While the early connection remains open, it receives `health` events every 30 seconds. XM multi sockets also receive an overall service health event with `scope: service`; each instrument has its own readiness/health stream.
- If the expected calculation time passes without a confirmed current-day calculation, health reports `calculation_status: delayed`; a failed check or stopped processor is reported as degraded.
- Connections opened after the first-candle threshold retain the regular snapshot and live-signal flow; they do not receive the pre-market countdown.

The first-candle threshold is derived from `MARKET_TIMEZONE`, `MARKET_START_TIME`, and each indicator's candle interval. With the default 09:15 IST market open, a 1-minute feed targets 09:16:10 IST; a 5-minute Supertrend feed targets 09:20:10 IST. The NIFTY option-chain 09:17:10 schedule is independent and is not used as a generic WebSocket readiness time.

The countdown is advisory; clients may animate the displayed seconds locally. The server remains authoritative for readiness and health. Existing signal event names and signal payloads are unchanged.
