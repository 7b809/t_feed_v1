#!/usr/bin/env bash
set -Eeuo pipefail

APP_NAME="opc_option_chain_stream"
PORT="\${API_PORT:-8003}"
HOST="\${API_HOST:-0.0.0.0}"
PID_FILE="\${APP_NAME}.pid"
LOG_DIR="logs"
STARTUP_LOG="\${LOG_DIR}/\${APP_NAME}_startup.log"
VENV_DIR="myenv"
PYTHON="\${VENV_DIR}/bin/python"

echo "=========================================="
echo "  OPC Option Chain Streaming Service"
echo "=========================================="
mkdir -p "$LOG_DIR"

if [[ -f "$PID_FILE" ]]; then
    OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ -n "$OLD_PID" ]] && kill -0 "$OLD_PID" 2>/dev/null; then
        if ps -p "$OLD_PID" -o args= | grep -q "uvicorn api:app"; then
            echo "Service already running: PID=$OLD_PID PORT=$PORT"
            exit 0
        fi
        echo "PID file belongs to another process; refusing to signal it."
        exit 1
    fi
    rm -f "$PID_FILE"
fi

if [[ ! -x "$PYTHON" ]]; then
    echo "Virtual environment not found: $PYTHON"
    echo "Create it with: python3 -m venv $VENV_DIR"
    exit 1
fi

"$PYTHON" -m pip install -r requirements.txt
"$PYTHON" -c "import fastapi, uvicorn, upstox_client, pymongo"

nohup "$PYTHON" -m uvicorn api:app --host "$HOST" --port "$PORT" --workers 1 \
    >"$STARTUP_LOG" 2>&1 &
PID=$!
echo "$PID" > "$PID_FILE"
sleep 2

if kill -0 "$PID" 2>/dev/null && ps -p "$PID" -o args= | grep -q "uvicorn api:app"; then
    echo "Service started: APP=$APP_NAME PID=$PID HOST=$HOST PORT=$PORT"
    echo "Startup log: $STARTUP_LOG"
else
    echo "Service failed to start:"
    tail -n 60 "$STARTUP_LOG" || true
    rm -f "$PID_FILE"
    exit 1
fi
