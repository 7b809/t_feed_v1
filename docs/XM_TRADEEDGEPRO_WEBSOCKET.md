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

Calculate the current-day signal state for one or more instruments directly from
Upstox historical and intraday candles. This endpoint does not require an active
WebSocket subscription or a pre-existing in-memory runtime:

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
the most recently generated signal today, even when the latest completed candle did
not generate a new signal. `signal_position` describes its relationship to the
latest completed candle:

- `LATEST_SIGNAL`: signal timestamp equals the latest completed candle timestamp.
- `LAST_SIGNAL`: most recent signal is from an earlier completed candle.
- `NO_SIGNAL`: current-day data exists, but no signal has been generated today.
- `UNAVAILABLE`: no usable completed candle data is available for the requested instrument.

The original calculator signal object is returned unchanged, including `timestamp_iso`,
`entry`, `initial_sl`, `tp1`, `tp2`, and `tp3`. Each result also includes
`last_completed_candle_at`, `signal_count`, and `updated_at`.

This endpoint calculates on demand: it fetches the configured historical warm-up
window and today's intraday candles, filters incomplete candles, and runs the same
XM-TradeEdgePro calculator used by the feed. It does not subscribe instruments,
reuse WebSocket in-memory runtime, or write cache/state files. Each instrument is
calculated independently, so one instrument's upstream failure does not prevent
other results from being returned. Duplicate keys are de-duplicated. Invalid keys
and requests exceeding the configured unique-instrument limit return HTTP 422.

Configure the maximum unique instrument count with:

```dotenv
XM_TRADEEDGEPRO_MAX_BATCH_SIZE=100
```

## REST endpoints

- `GET /api/v1/xm-tradeedgepro/status` — service and active instrument status.
- `GET /api/v1/xm-tradeedgepro/{instrument_key}/latest` — latest today's snapshot for one instrument.
- `POST /api/v1/xm-tradeedgepro/latest/batch` — latest/last signal objects for multiple instruments.

## Calculation and data rules

The existing calculator and single-instrument feed are reused without duplicating indicator logic:

- 15 calendar days of historical 1-minute warm-up plus today's intraday candles.
- Historical and intraday candles are merged by timestamp; intraday rows win duplicates.
- Only completed 1-minute candles are used; a candle's open timestamp plus one minute must be at or before current IST time.
- Snapshots are scoped to the current IST date; warm-up history is not returned.
- Signal deduplication and numbering remain independent per instrument/day.
- Existing calculator settings and signal payload are unchanged.

## Persistence and environment

XM-TradeEdgePro does not persist calculated signals or runtime cache data to
backend files. WebSocket runtime data, when a client is actively subscribed, is
ephemeral and exists only to serve that live connection. The batch REST endpoint
always recalculates from Upstox candle data and does not read that ephemeral state.

Relevant configuration:

```dotenv
XM_TRADEEDGEPRO_ENABLED=true
XM_TRADEEDGEPRO_WARMUP_DAYS=15
XM_TRADEEDGEPRO_POLL_SECONDS=15
XM_TRADEEDGEPRO_MAX_WORKERS=3
XM_TRADEEDGEPRO_FETCH_TIMEOUT_SECONDS=30
XM_TRADEEDGEPRO_MAX_INSTRUMENTS_PER_CONNECTION=50
```
