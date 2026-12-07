#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

APP_NAME="opc_option_chain_stream"
PID_FILE="${APP_NAME}.pid"

echo "Stopping $APP_NAME..."
if [[ ! -f "$PID_FILE" ]]; then
    echo "Service is not running (PID file not found)."
    exit 0
fi

PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ -z "$PID" ]] || ! [[ "$PID" =~ ^[0-9]+$ ]]; then
    echo "Invalid PID file; removing it."
    rm -f "$PID_FILE"
    exit 0
fi
if ! kill -0 "$PID" 2>/dev/null; then
    echo "Process already stopped."
    rm -f "$PID_FILE"
    exit 0
fi
if ! ps -p "$PID" -o args= | grep -q "uvicorn api:app"; then
    echo "PID $PID is not this service; refusing to kill it."
    exit 1
fi

kill "$PID"
for _ in {1..15}; do
    if ! kill -0 "$PID" 2>/dev/null; then
        rm -f "$PID_FILE"
        echo "Service stopped gracefully."
        exit 0
    fi
    sleep 1
done

echo "Graceful shutdown timed out; sending SIGKILL."
kill -9 "$PID"
sleep 1
if kill -0 "$PID" 2>/dev/null; then
    echo "ERROR: process $PID is still active."
    exit 1
fi
rm -f "$PID_FILE"
echo "Service stopped."
