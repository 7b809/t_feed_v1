#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")"

APP_NAME="nifty_signal_analysis_api"
APP_MODULE="api.main:app"
PORT="${PORT:-8006}"
HOST="${HOST:-0.0.0.0}"
PID_FILE="${PID_FILE:-${APP_NAME}.pid}"
LOG_DIR="${LOG_DIR:-logs}"
LOG_FILE="$LOG_DIR/start.log"
VENV_DIR="${VENV_DIR:-myenv}"
REQUIREMENTS_FILE="requirements.txt"
HEALTH_URL="http://127.0.0.1:$PORT/health"
STARTUP_TIMEOUT="${STARTUP_TIMEOUT:-45}"

mkdir -p "$LOG_DIR"
exec > >(tee -a "$LOG_FILE") 2>&1
log() { printf '[%s] [START] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*"; }

notify() {
    local level="$1" title="$2" message="$3"
    local py="$VENV_DIR/bin/python"
    [[ -x "$py" ]] || py="$(command -v python3 || true)"
    [[ -n "$py" ]] || return 0
    "$py" -c 'import sys; from core.telegram_notifier import notify; notify(sys.argv[1], sys.argv[2], sys.argv[3])' "$title" "$message" "$level" >/dev/null 2>&1 || true
}

on_error() {
    local code=$?
    log "ERROR: startup failed at line $LINENO (exit=$code)"
    notify ERROR "Signal Analysis API startup failed" "Host: $(hostname) | Port: $PORT | Exit: $code | Check logs/start.log"
    exit "$code"
}
trap on_error ERR

process_matches_app() {
    local pid="$1"
    [[ -r "/proc/$pid/cmdline" ]] || return 1
    tr '\0' ' ' < "/proc/$pid/cmdline" | grep -Fq "$APP_MODULE"
}

log "Starting $APP_NAME ($APP_MODULE) on port $PORT"

if [[ -f "$PID_FILE" ]]; then
    OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ "$OLD_PID" =~ ^[0-9]+$ ]] && kill -0 "$OLD_PID" 2>/dev/null && process_matches_app "$OLD_PID"; then
        log "Application already running (PID=$OLD_PID, port=$PORT)."
        exit 0
    fi
    log "Removing stale or mismatched PID file."
    rm -f "$PID_FILE"
fi

if [[ ! -d "$VENV_DIR" ]]; then
    log "Creating virtual environment: $VENV_DIR"
    python3 -m venv "$VENV_DIR"
fi
PYTHON="$VENV_DIR/bin/python"
export PATH="$VENV_DIR/bin:$PATH"
[[ -x "$PYTHON" ]] || { log "ERROR: Missing virtualenv Python: $PYTHON"; exit 1; }
[[ -f "$REQUIREMENTS_FILE" ]] || { log "ERROR: Missing $REQUIREMENTS_FILE"; exit 1; }

log "Installing/verifying Python dependencies."
"$PYTHON" -m pip install --upgrade pip
"$PYTHON" -m pip install -r "$REQUIREMENTS_FILE"

if ! command -v agy >/dev/null 2>&1; then
    log "ERROR: agy CLI is not available on PATH for this service user."
    exit 1
fi
log "Antigravity CLI: $(command -v agy)"
"$PYTHON" -c "import fastapi, uvicorn, jsonschema; import api.main; print('Application imports: OK')"

log "Launching Uvicorn with one worker."
nohup "$PYTHON" -m uvicorn "$APP_MODULE" --host "$HOST" --port "$PORT" --workers 1 >> "$LOG_DIR/uvicorn.log" 2>&1 &
APP_PID=$!
printf '%s\n' "$APP_PID" > "$PID_FILE"
log "Process launched (PID=$APP_PID); waiting up to $STARTUP_TIMEOUT seconds for health."

deadline=$((SECONDS + STARTUP_TIMEOUT))
healthy=0
while (( SECONDS < deadline )); do
    if ! kill -0 "$APP_PID" 2>/dev/null; then
        log "ERROR: Uvicorn exited before becoming healthy."
        tail -n 60 "$LOG_DIR/uvicorn.log" || true
        rm -f "$PID_FILE"
        exit 1
    fi
    if "$PYTHON" -c 'import sys,urllib.request; urllib.request.urlopen(sys.argv[1], timeout=2)' "$HEALTH_URL" >/dev/null 2>&1; then
        healthy=1
        break
    fi
    sleep 1
done

if [[ "$healthy" -ne 1 ]]; then
    log "ERROR: Health check timed out."
    tail -n 60 "$LOG_DIR/uvicorn.log" || true
    kill "$APP_PID" 2>/dev/null || true
    rm -f "$PID_FILE"
    exit 1
fi

log "SUCCESS: $APP_NAME is healthy. PID=$APP_PID HOST=$HOST PORT=$PORT"
notify SUCCESS "Signal Analysis API started" "App: $APP_NAME | PID: $APP_PID | Port: $PORT | Host: $HOST"
