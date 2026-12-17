#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")"
HOST="${API_HOST:-0.0.0.0}"
PORT="${API_PORT:-8001}"
VENV="${VENV_DIR:-myenv}"
PID_FILE="consumer-agent.pid"
LOG_DIR="${LOG_DIR:-logs}"
mkdir -p "$LOG_DIR"
if [[ -f "$PID_FILE" ]]; then
  pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    echo "Already running (PID $pid)."; exit 0
  fi
  rm -f "$PID_FILE"
fi
[[ -x "$VENV/bin/python" ]] || python3 -m venv "$VENV"
PY="$VENV/bin/python"
"$PY" -m pip install --upgrade pip
"$PY" -m pip install -r requirements.txt
nohup "$PY" -m uvicorn main:app --host "$HOST" --port "$PORT" >>"$LOG_DIR/startup.log" 2>&1 &
pid=$!
echo "$pid" > "$PID_FILE"
sleep 2
if kill -0 "$pid" 2>/dev/null; then
  echo "Started PID $pid at http://$HOST:$PORT"
else
  rm -f "$PID_FILE"; tail -n 50 "$LOG_DIR/startup.log" || true; exit 1
fi
