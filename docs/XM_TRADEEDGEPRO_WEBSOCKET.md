# XM-TradeEdgePro Feed

## Single-instrument WebSocket

The existing direct-instrument endpoint remains supported:

```text
/ws/xm-tradeedgepro/{instrument_key}
```

Example:

```javascript
const key = "NSE_FO|52791";
const ws = new WebSocket(
  `wss://YOUR_DOMAIN/ws/xm-tradeedgepro/${encodeURIComponent(key)}`
);
```

## Multi-instrument WebSocket

Connect once, then send an instrument list:

```text
/ws/xm-tradeedgepro/multi
```

```javascript
const ws = new WebSocket("wss://YOUR_DOMAIN/ws/xm-tradeedgepro/multi");

const instruments = [
  { instrument_key: "NSE_FO|52800", trading_symbol: "NIFTY 25750 CE 15 DEC 26" },
  { instrument_key: "NSE_FO|52801", trading_symbol: "NIFTY 25750 PE 15 DEC 26" },
  { instrument_key: "NSE_FO|52802", trading_symbol: "NIFTY 25800 CE 15 DEC 26" },
  { instrument_key: "NSE_FO|52803", trading_symbol: "NIFTY 25800 PE 15 DEC 26" },
  { instrument_key: "NSE_FO|52812", trading_symbol: "NIFTY 25850 CE 15 DEC 26" },
  { instrument_key: "NSE_FO|52786", trading_symbol: "NIFTY 25550 CE 15 DEC 26" }
];

ws.onopen = () => {
  ws.send(JSON.stringify({ action: "subscribe", instruments }));
};

ws.onmessage = (event) => {
  const message = JSON.parse(event.data);
  switch (message.event) {
    case "connection_ack":
    case "subscription_ack":
    case "instrument_ready":
    case "instrument_error":
    case "instrument_snapshot":
    case "signal":
    case "unsubscription_ack":
    case "pong":
      console.log(message.event, message);
      break;
    default:
      console.log("XM-TradeEdgePro event", message);
  }
};
```

### Event lifecycle

- `connection_ack`: socket accepted; includes the configured per-connection instrument limit.
- `instrument_snapshot`: emitted independently as each instrument finishes initialization. `data.signals` contains today's IST signals only.
- `instrument_ready`: that instrument is initialized and subscribed.
- `subscription_ack`: per-instrument initialization results, including failures; one failed instrument does not cancel successful subscriptions.
- `signal`: live confirmed signal. It contains the original signal fields plus `event`, `indicator`, and the originating `instrument` key.
- `instrument_error`: an instrument-specific validation or warm-up failure.
- `protocol_error` / `subscription_error`: malformed messages or invalid subscription requests.
- `pong`: response to an application-level `{"action":"ping"}`.

Each outgoing message is serialized through one writer task per client socket. The shared instrument processor is reference-counted: multiple clients subscribing to the same key reuse one calculation/polling runtime; disconnecting one client does not stop feeds still used by other clients.

### Dynamic subscription changes

Add instruments on the same connection:

```javascript
ws.send(JSON.stringify({
  action: "subscribe",
  instruments: [
    { instrument_key: "NSE_FO|52820", trading_symbol: "NIFTY 25900 CE 15 DEC 26" }
  ]
}));
```

Remove instruments:

```javascript
ws.send(JSON.stringify({
  action: "unsubscribe",
  instrument_keys: ["NSE_FO|52800"]
}));
```

Heartbeat:

```javascript
ws.send(JSON.stringify({ action: "ping" }));
```

### Subscription limit

Configure the maximum number of unique instruments on one client connection:

```dotenv
XM_TRADEEDGEPRO_MAX_INSTRUMENTS_PER_CONNECTION=50
```

The default is 50. Duplicate keys in one request are de-duplicated. The server validates each direct Upstox key against its instrument catalog; the submitted trading symbol is client context only and is not used as authoritative metadata.

## Batch latest-signal REST API

Calculate signal state for one or more instruments directly from Upstox
historical and intraday candles. The response returns the latest signal across
the configured available candle-history window, including signals from previous
trading sessions. This endpoint does not require an active WebSocket subscription
or a pre-existing in-memory runtime:

```http
POST /api/v1/xm-tradeedgepro/latest/batch
Content-Type: application/json
```

Request:

```json
{
  "instruments": [
    {
      "instrument_key": "NSE_FO|52803",
      "trading_symbol": "NIFTY 25800 PE 15 DEC 26"
    },
    {
      "instrument_key": "NSE_FO|52812",
      "trading_symbol": "NIFTY 25850 CE 15 DEC 26"
    },
    {
      "instrument_key": "NSE_FO|52813",
      "trading_symbol": "NIFTY 25850 PE 15 DEC 26"
    },
    {
      "instrument_key": "NSE_FO|52814",
      "trading_symbol": "NIFTY 25900 CE 15 DEC 26"
    },
    {
      "instrument_key": "NSE_FO|52816",
      "trading_symbol": "NIFTY 25950 CE 15 DEC 26"
    }
  ]
}
```

Each item must include both `instrument_key` and `trading_symbol`. The key is the canonical feed/catalog identity; the supplied symbol is retained as descriptive response metadata. The previous `instrument_keys` string-array format remains accepted for backward compatibility.

The response includes one result per unique instrument. `latest_signal` contains
the most recent signal in the available candle-history window, even when no signal
was generated today. `signal_position` describes its relationship to the latest
completed candle:

- `LATEST_SIGNAL`: signal timestamp equals the latest completed candle timestamp.
- `LAST_SIGNAL`: the latest available signal is from an earlier completed candle,
  including a previous trading session.
- `NO_SIGNAL`: no signal exists in the available candle-history window.
- `UNAVAILABLE`: no usable completed candle data is available for the requested instrument.

Each result includes `signal_count` (signals in the available history window),
`today_signal_count` (signals dated today in IST), `signal_date` (date of
`latest_signal` in IST, or null), `last_completed_candle_at`, and `updated_at`.
When there is no signal today but an older signal exists, the message says
"No new signal today; showing the last available signal". The original signal
payload remains intact, including entry, stop-loss, targets, indicator values,
trade ID, and timestamp.

This endpoint calculates on demand: it fetches the configured historical warm-up
window and today's intraday candles, filters incomplete candles, and runs the same
XM-TradeEdgePro calculator used by the feed. Signals are retained across all dates
in that supplied window; signal numbering still resets independently for each
instrument and trading session. It does not subscribe instruments, reuse WebSocket
in-memory runtime, or write cache/state files. Each instrument is calculated
independently, so one instrument's upstream failure does not prevent other results
from being returned. Duplicate keys are de-duplicated. Invalid keys and requests
exceeding the configured unique-instrument limit return HTTP 422.

Configure the maximum unique instrument count with:

```dotenv
XM_TRADEEDGEPRO_MAX_BATCH_SIZE=100
```

## REST endpoints

- `GET /api/v1/xm-tradeedgepro/status` — service and active instrument status.
- `GET /api/v1/xm-tradeedgepro/{instrument_key}/latest` — latest today's snapshot for one instrument.
- `POST /api/v1/xm-tradeedgepro/latest/batch` — latest signal from available history for multiple instruments (normal and advanced modes).

## Calculation and data rules

The existing calculator and single-instrument feed are reused without duplicating indicator logic:

- 15 calendar days of historical 1-minute warm-up plus today's intraday candles.
- Historical and intraday candles are merged by timestamp; intraday rows win duplicates.
- Only completed 1-minute candles are used; a candle's open timestamp plus one minute must be at or before current IST time.
- Snapshots are scoped to the current IST date; warm-up history is not returned.
- Signal deduplication and numbering remain independent per instrument/day.
- Signal direction is normalized to `BUY` or `SELL`; `side` remains `LONG` or `SHORT`, and `trend` remains the independent trend-state value.
- Every signal includes `vp_poc`, `vp_vah`, and `vp_val` from a session-only volume profile. Candle volume is distributed evenly over the tick-sized bins touched by its low-high range; POC is the highest-volume bin and VAH/VAL expand from POC to include 70% of session volume.
- Each signal's volume profile uses only completed candles from that same IST trading session up to and including its own candle. No future candles and no prior-session candles contribute. Tick size comes from instrument metadata `tick_size`, defaulting to 0.05.
- Historical warm-up candles remain calculation-only; persisted snapshots and WebSocket initial history contain today's signals only.

## Persistence and environment

The live feed atomically persists its daily signal snapshot beneath
`data/xm_tradeedgepro/`. Persisted signal arrays are restricted to the snapshot's
IST trading date; historical warm-up candles and prior-session signals are not
written into the daily signal list. WebSocket clients receive the same today's
signal history in the initial `instrument_snapshot`, followed by new completed
signals as `signal` events. Reconnecting clients receive a fresh current-day
snapshot. The batch REST endpoint remains an on-demand calculation and does not
read or write the live WebSocket runtime cache.

Relevant configuration:

```dotenv
XM_TRADEEDGEPRO_ENABLED=true
XM_TRADEEDGEPRO_WARMUP_DAYS=15
XM_TRADEEDGEPRO_POLL_SECONDS=15
XM_TRADEEDGEPRO_MAX_WORKERS=3
XM_TRADEEDGEPRO_FETCH_TIMEOUT_SECONDS=30
XM_TRADEEDGEPRO_MAX_INSTRUMENTS_PER_CONNECTION=50
```


## Advanced batch mode (option chain + XM-TradeEdgePro)

Set adv to true in the batch request to generate the option universe through the
existing algoai CLI, calculate XM-TradeEdgePro for those contracts, and return
both datasets in one response. The normal batch request is unchanged when
adv is omitted or false.

Example:

```http
POST /api/v1/xm-tradeedgepro/latest/batch
Content-Type: application/json
```

```json
{
  "adv": true,
  "index": "NIFTY",
  "expiry": "2026-12-22"
}
```

When expiry is omitted, the service chooses the nearest eligible expiry in
the local all_instruments.json catalog for the requested index. At/after
16:00 IST, an expiry for the current date is skipped. An explicit ISO
YYYY-MM-DD expiry always takes priority.

The service executes the configured command without a shell:

```bash
algoai run index-option-instruments --index NIFTY --expiry 2026-12-22
```

The command must write one JSON object to stdout with metadata and
instruments fields. Its option-chain fields (including Greeks, LTP, OI,
volume and previous close) are retained under each result's option_chain.
The existing latest_batch() method supplies the tradeedgepro result.
Instrument matching uses instrument_key; malformed/duplicate CLI rows are
skipped or de-duplicated, and individual TradeEdgePro failures remain isolated.

Optional direct instruments or legacy instrument_keys may also be supplied
in advanced mode. They are appended after generated contracts; generated
option-chain rows remain authoritative for duplicate keys. The combined unique
count is still bounded by XM_TRADEEDGEPRO_MAX_BATCH_SIZE.

Configuration:

```dotenv
XM_TRADEEDGEPRO_OPTION_CLI_EXECUTABLE=algoai
XM_TRADEEDGEPRO_OPTION_CLI_CWD=/home/ubuntu/TheProjects/novag7/algoapp
XM_TRADEEDGEPRO_OPTION_CLI_TIMEOUT_SECONDS=60
```

The CLI working directory is deployment-specific. Set it to the directory from
which algoai run index-option-instruments works under the same OS user that
runs the FastAPI process. The executable must also be available in that
process's PATH or configured as an absolute path.


## Standard signal payload

Both the initial WebSocket snapshot's `data.signals[]` and subsequent live
`signal` events use the same signal fields:

```json
{
  "instrument": "NSE_INDEX|Nifty 50",
  "contract": "INDEX",
  "expiry": null,
  "signal": "SELL",
  "side": "SHORT",
  "trade_id": "NIFTY_SHORT_20261216_151400_IST_0038",
  "signal_no": 38,
  "time": "16-Dec-2026 03:14:00 PM IST",
  "timestamp_iso": "2026-12-16T15:14:00+05:30",
  "price": 25656.35,
  "entry": 25656.35,
  "initial_sl": 25688.43,
  "tp1": 25624.27,
  "tp2": 25592.19,
  "tp3": 25560.12,
  "rsi": 35.99,
  "ema150": 25692.02,
  "ema250": 25715.15,
  "hma55": 25673.19,
  "macd_histogram": -1.81,
  "adx": 11.81,
  "trend": -1,
  "vp_poc": 25675.42,
  "vp_vah": 25698.25,
  "vp_val": 25655.64
}
```

`signal` expresses direction only (`BUY`/`SELL`); `side` expresses
position direction (`LONG`/`SHORT`). `trend` is an independent indicator
state and must not be inferred from the signal label. Volume-profile fields are
computed as-of each signal candle using the current session's cumulative
completed-candle volume profile.
