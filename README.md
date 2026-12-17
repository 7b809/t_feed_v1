# Consumer Agent

Daily NIFTY option-instrument isolation service. Runs on weekdays using Asia/Kolkata time.

## Daily workflow

- **09:00:00:** Check MongoDB, retrieve and validate the Upstox access token, validate the Telegram bot, and send a readiness notification.
- **09:16:10:** Fetch OHLC for only `NSE_INDEX|Nifty 50`, read `last_price`, and calculate the target strike using `ceil(last_price / 50) * 50`.
- **09:18:10:** Request `{EMA_BASE_URL}/api/v1/market-data/websocket-instruments?index=NIFTY&type=options`. For `in_progress`, retry every 30 seconds for at most 10 total attempts. Select the nearest complete CE/PE pair with matching strike and expiry; prefer the higher strike on equal-distance ties. If no complete pair exists, select the nearest available group and preserve whichever side(s) exist.

After isolation, the latest result is atomically written to `storage/isolated/instruments_data.json`, and Telegram receives a formatted notification.

## MongoDB audit

Database: `MONGO_DB_NAME` (default `UPSTOX_APP_V2`).

Collection: `ISOLATION_EVENTS_COLLECTION` (default `isolation_events`).

Exactly one daily document is maintained per trading date, with `_id` set to `YYYY-MM-DD`. Each stage updates the same document and appends timestamped entries to its `events` array. The document also stores readiness results, OHLC request/result, strike calculation, instrument API status/counts, isolated CE/PE details, JSON file path, workflow status, and errors.

## Environment

Copy `.env.example` to `.env` and set:
- MongoDB URI/database/token collection/token document
- `EMA_BASE_URL`
- `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`

Do not commit `.env` or runtime isolation JSON.

## Run

```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8001
```

The scheduler starts with the application process. Keep one application worker/instance active to avoid duplicate scheduled jobs. The weekday schedule does not currently query an NSE holiday calendar; on weekdays it will run even if the exchange is closed.

## Endpoints

- `GET /` — application identity/status
- `GET /health` — process health only; it does not assert external dependency readiness
