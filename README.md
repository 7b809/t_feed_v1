# Consumer Agent

Daily NIFTY option isolation, minute OHLC history and live indicator-feed collector.

## Daily workflow

- **09:00:00 Asia/Kolkata:** MongoDB, Upstox token and Telegram readiness checks.
- **09:16:10:** Fetch NIFTY 50 OHLC and calculate the target strike using `ceil(last_price / 50) * 50`.
- **09:18:10:** Fetch option instruments, retry incomplete processing, select the nearest complete CE/PE pair (same expiry and strike), and persist isolation.
- **After successful isolation:** Start independent XM-TradeEdgePro and Supertrend 1-minute WebSocket clients for NIFTY and each available isolated option leg.
- **Every minute at second 10:** Fetch one-minute OHLC for NIFTY 50 and the selected CE/PE instruments. Collection begins on the first scheduled tick after today's isolation is saved and continues through `MARKET_CLOSE` plus the 10-second completion buffer.

## Minute OHLC files

Each instrument is stored separately under `storage/isolated/candles_data/{trading_symbol}.json`:
- `NIFTY.json` for the NIFTY 50 index.
- One file for each selected option trading symbol.

Each file contains the trading date, instrument key, 1-minute interval and an ordered `candles` array. A scheduler tick at **09:20:10** records the completed candle ending at **09:20:00** (09:19:00–09:20:00), using Upstox's `prev_ohlc` field as the completed-minute OHLC. The response also retains `live_ohlc`, last price, volume, raw quote and request timestamp. Duplicate candle-end timestamps are ignored. Files are atomically replaced and reset for a new trading date.

The configured close time is treated as the final candle boundary; therefore the final request is allowed at `MARKET_CLOSE` + 10 seconds (for example, 15:40:10 when close is 15:40).

## HTTP client policy

All application-managed HTTP REST requests that do not use an official provider SDK must use the `requests` package. This includes EMA service API calls and Telegram Bot API calls. The official Upstox Python SDK is retained for Upstox REST endpoints. WebSocket connections continue to use `websocket-client`.

## Live feed collection

WebSocket base URL is configured using `EMA_WS_BASE_URL=wss://ema.novag7.in`.

- XM-TradeEdgePro: `/ws/xm-tradeedgepro/{URL-encoded-instrument-key}`
- Supertrend index: `/ws/supertrend/interval/1m/index/NIFTY`
- Supertrend option: `/ws/supertrend/interval/1m/instrument/{URL-encoded-instrument-key}`

The option-scoped Supertrend path follows the instrument-scoped route convention; confirm it matches the deployed EMA service router before production rollout.

Each symbol has one daily file at `storage/websockets_feed/{trading_symbol}.json`. Events from both indicators are appended with their indicator name and IST receive timestamp. Files are reset on the next IST trading date, written atomically, and protected by per-symbol locks. Reconnects are independent per feed; one failed socket does not stop the others.

Telegram feed notifications are sent only after a server-side ready event: XM `feed_ready/status=connected`; Supertrend `connection_ack/status=connected` (or a connected snapshot/feed_ready event). Socket handshake alone does not trigger a notification. Feed-ready notifications are sent once per feed per process; reconnects do not repeatedly notify.

## MongoDB audit

Database: `MONGO_DB_NAME` (default `UPSTOX_APP_V2`). Collection: `ISOLATION_EVENTS_COLLECTION` (default `isolation_events`). One document per date is updated with readiness, OHLC, strike calculation, isolation, feed worker startup and timestamped workflow events.

## Environment and run

Copy `.env.example` to `.env`, configure MongoDB, EMA endpoints and Telegram credentials, then:

```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8001
```

Market session boundaries are configurable in `.env` using `MARKET_OPEN_HOUR`, `MARKET_OPEN_MINUTE`, `MARKET_CLOSE_HOUR` and `MARKET_CLOSE_MINUTE`. Defaults are 09:15–15:40 Asia/Kolkata.

Keep one application worker/instance active to avoid duplicate scheduled jobs and duplicate feed clients. Scheduler currently runs Monday-Friday without an NSE holiday-calendar check.
