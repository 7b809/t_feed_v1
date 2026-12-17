# Consumer Agent

FastAPI-based NIFTY option isolation, market-data collection and WebSocket feed consumer.

## Run locally (Windows)

1. Open the repository folder in VS Code.
2. Create/activate the project environment: `python -m venv myenv`.
3. Run `run.bat` (it installs `requirements.txt` and starts Uvicorn).
4. Configure a local `.env` from `.env.example`.

VS Code is configured to prefer `myenv/Scripts/python.exe` on Windows. On Linux, select `myenv/bin/python` using **Python: Select Interpreter**. The repository root is included in Pylance's analysis paths so imports such as `from core.config import ...` resolve when the repository root is opened as the workspace.

## Runtime data

The application writes persistent operational state to `storage/`:
- `storage/isolated/instruments_data.json` — current trading-day isolation snapshot.
- `storage/isolated/candles_data/` — per-instrument completed-minute OHLC records.
- `storage/websockets_feed/` — per-symbol WebSocket feed records.

Normal startup and project updates must not clear this directory. Back it up before any manual cleanup. Logs may be rotated or backed up separately.

## Run tests

```bash
python -m pip install -r requirements.txt
python -m pytest -q
```

## Services and schedule

The scheduler uses `TIMEZONE=Asia/Kolkata`: weekday readiness at 09:00, NIFTY OHLC at 09:16:10, option isolation at 09:18:10, then completed-minute OHLC collection at second 10 each minute while within the configured market window. The collector requires today's isolation snapshot.

## Configuration

Copy `.env.example` to `.env` and provide MongoDB, Upstox and Telegram settings. Never commit secrets.
