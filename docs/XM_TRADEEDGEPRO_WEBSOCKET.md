# XM-TradeEdgePro Feed

## WebSocket

Connect directly using an Upstox instrument key:

\`\`\`text
/ws/xm-tradeedgepro/{instrument_key}
\`\`\`

Example:

\`\`\`javascript
const key = "NSE_FO|52791";
const ws = new WebSocket(
  \`wss://YOUR_DOMAIN/ws/xm-tradeedgepro/\${encodeURIComponent(key)}\`
);
\`\`\`

The backend resolves contract, underlying, expiry and trading symbol from the
shared instrument catalog. The client does not submit those fields.

## Message lifecycle

1. \`connection_ack\` — accepted connection and starts/joins instrument warm-up.
2. \`snapshot\` — all signals for the current IST date, after warm-up completes.
3. \`feed_ready\` — the initial snapshot is ready.
4. \`signal\` — each newly detected confirmed signal is sent as one object.

The signal object preserves the supplied reference fields:
\`instrument\`, \`contract\`, \`expiry\`, \`signal\`, \`side\`, \`trade_id\`,
\`signal_no\`, \`time\`, \`timestamp_iso\`, \`price\`, \`entry\`,
\`initial_sl\`, \`tp1\`, \`tp2\`, \`tp3\`, \`rsi\`, \`ema150\`, \`ema250\`,
\`hma55\`, \`macd_histogram\`, \`adx\`, and \`trend\`.
Live messages add \`event: "signal"\` and \`indicator: "xm_tradeedgepro"\`.

## Calculation rules

The calculator is a direct Python port of the supplied XM-TradeEdgePro
reference implementation:

- Supertrend signal source is OHLC4, factor 5.0, Wilder ATR length 10.
- BUY/SELL events use strict close/Supertrend crossover/crossunder tests.
- RSI uses Wilder length 14.
- EMA150 and EMA250 use the source's pandas EMA calculation.
- HMA55 uses WMA(27), WMA(55), then WMA(round(sqrt(55))).
- MACD histogram uses 12/26/9.
- ADX uses DMI 14 and ADX smoothing 14.
- Trend classification uses EMA200 and Wilder ATR200 multiplied by 2.
- Stop uses Wilder ATR14 multiplied by 2.2 and the sequential Supertrend
  trigger state from the reference script.
- Targets use 1R, 2R and 3R using \`risk = entry - initial_sl\`.
- Signal names are STRONG_BUY/STRONG_SELL when signal direction agrees
  with trend; otherwise BUY/SELL. Side remains LONG/SHORT.

## Candle and snapshot policy

The service fetches 15 calendar days of historical 1-minute candles ending
yesterday, then today's intraday candles. It merges by timestamp, with the
intraday row winning duplicates, sorts chronologically, and calculates the
indicator over the complete warm-up series.

Only candles whose open timestamp plus one full minute is at or before the
current IST time are passed to the calculator. Forming candles are excluded.
The initial snapshot contains signals whose timestamp date equals today's
Asia/Kolkata date. Warm-up history is never included in the snapshot.

The reference script polls every 15 seconds and stops polling after 15:45 IST.
This feed retains those defaults. Newly generated signals are deduplicated by
(timestamp_iso, signal) before broadcast. Signal numbering restarts at 1 each
IST day for each instrument.

## Persistence and configuration

Runtime state is stored atomically in:

\`\`\`text
storage/mega/_xm_tradeedgepro/{safe_instrument_key}.json
\`\`\`

Environment variables:

\`\`\`dotenv
XM_TRADEEDGEPRO_ENABLED=true
XM_TRADEEDGEPRO_WARMUP_DAYS=15
XM_TRADEEDGEPRO_POLL_SECONDS=15
XM_TRADEEDGEPRO_MAX_WORKERS=3
XM_TRADEEDGEPRO_FETCH_TIMEOUT_SECONDS=30
\`\`\`

Status endpoint: \`GET /api/v1/xm-tradeedgepro/status\`

Latest snapshot endpoint:
\`GET /api/v1/xm-tradeedgepro/{instrument_key}/latest\`
