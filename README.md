# Real-Time Trading Signal

FastAPI application for market-data ingestion, daily Pivot Levels, live
Supertrend signals, and XM-TradeEdgePro signals.

## Active services

- **MEGA archive** — retrieves and safely extracts the configured instrument archive.
- **Pivot Levels** — calculates daily levels from the first completed 09:15–09:16 IST candle.
- **Supertrend** — independent confirmed-signal feeds for configured candle intervals.
- **XM-TradeEdgePro** — single- and multi-instrument confirmed signal feeds, plus batch latest-signal APIs.

## Run locally

```bash
python -m venv myenv
source myenv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Set the MongoDB, MEGA, market-data access and optional notification settings in
`.env` before starting the application.

## Main endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Health check |
| GET | `/api/v1/info` | Application capabilities |
| GET | `/api/v1/levels` | Latest Pivot Levels for all configured indexes |
| GET | `/api/v1/levels/available` | Available index catalog |
| POST | `/api/v1/levels/refresh` | Recompute Pivot Levels |
| GET | `/api/v1/supertrend/status` | Supertrend service status |
| GET | `/api/v1/supertrend/{instrument_key}/latest` | Latest Supertrend snapshot |
| POST | `/api/v1/supertrend/subscribe/{instrument_key}` | Subscribe to Supertrend |
| GET | `/api/v1/xm-tradeedgepro/status` | XM-TradeEdgePro service status |
| POST | `/api/v1/xm-tradeedgepro/latest/batch` | Calculate latest signals for a batch |
| GET | `/api/v1/xm-tradeedgepro/{instrument_key}/latest` | Latest signal for one instrument |

When `API_KEY` is configured, Pivot Levels write endpoints require the
`X-API-Key` header.

## WebSockets

### Supertrend

```text
/ws/supertrend/index/{underlying}
/ws/supertrend/{instrument_key}
/ws/supertrend/interval/{interval}/index/{underlying}
/ws/supertrend/interval/{interval}/{instrument_key}
```

Default intervals: `1m,5m,15m,30m`. Configure with
`SUPERTREND_INTERVALS`. See
[Multi-Interval Supertrend Feeds](docs/SUPERTREND_MULTI_INTERVAL.md).

### XM-TradeEdgePro

```text
/ws/xm-tradeedgepro/{instrument_key}
/ws/xm-tradeedgepro/multi
```

The multi-instrument socket accepts dynamic subscribe/unsubscribe messages.
See [XM-TradeEdgePro WebSocket Guide](docs/XM_TRADEEDGEPRO_WEBSOCKET.md).

## Logging and error handling

Application logs are written under `LOGS_DIR`, including the combined
`fastapp_project.log`. Service failures include the instrument and processing
context where available. Background service errors are logged with exception
tracebacks; a failure for one instrument should not silently stop unrelated
instrument processing.

## Tests

```bash
python -m pytest -q
```
