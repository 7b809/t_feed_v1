#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")"

APP_NAME="nifty_signal_analysis_api"
APP_MODULE="api.main:app"
PID_FILE="${PID_FILE:-${APP_NAME}.pid}"
PORT="${PORT:-8006}"
LOG_DIR="${LOG_DIR:-logs}"
LOG_FILE="$LOG_DIR/stop.log"
STOP_TIMEOUT="${STOP_TIMEOUT:-20}"

mkdir -p "$LOG_DIR"
exec > >(tee -a "$LOG_FILE") 2>&1
log() { printf '[%s] [STOP] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*"; }

notify() {
    local level="$1" title="$2" message="$3"
    local py="myenv/bin/python"
    [[ -x "$py" ]] || py="$(command -v python3 || true)"
    [[ -n "$py" ]] || return 0
    "$py" -c 'import sys; from core.telegram_notifier import notify; notify(sys.argv[1], sys.argv[2], sys.argv[3])' "$title" "$message" "$level" >/dev/null 2>&1 || true
}

on_error() {
    local code=$?
    log "ERROR: shutdown failed at line $LINENO (exit=$code)"
    notify ERROR "Signal Analysis API shutdown failed" "PID file: $PID_FILE | Exit: $code | Check logs/stop.log"
    exit "$code"
}
trap on_error ERR

process_matches_app() {
    local pid="$1"
    [[ -r "/proc/$pid/cmdline" ]] || return 1
    tr '\0' ' ' < "/proc/$pid/cmdline" | grep -Fq "$APP_MODULE"
}

log "Stopping $APP_NAME on port $PORT."
if [[ ! -f "$PID_FILE" ]]; then
    log "PID file not found; application is not registered as running."
    exit 0
fi

APP_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ ! "$APP_PID" =~ ^[0-9]+$ ]]; then
    log "WARNING: Invalid PID file. Removing it."
    rm -f "$PID_FILE"
    exit 0
fi
if ! kill -0 "$APP_PID" 2>/dev/null; then
    log "Process $APP_PID is not running. Removing stale PID file."
    rm -f "$PID_FILE"
    exit 0
fi
if ! process_matches_app "$APP_PID"; then
    log "ERROR: PID $APP_PID does not match $APP_MODULE. Refusing to kill unrelated process."
    exit 1
fi

log "Sending graceful SIGTERM to PID $APP_PID."
kill -TERM "$APP_PID"
deadline=$((SECONDS + STOP_TIMEOUT))
while (( SECONDS < deadline )); do
    kill -0 "$APP_PID" 2>/dev/null || break
    sleep 1
done

if kill -0 "$APP_PID" 2>/dev/null; then
    process_matches_app "$APP_PID" || { log "Process identity changed; refusing SIGKILL."; exit 1; }
    log "Graceful shutdown timed out; sending SIGKILL."
    kill -KILL "$APP_PID"
fi

for _ in {1..5}; do
    kill -0 "$APP_PID" 2>/dev/null || break
    sleep 1
done
if kill -0 "$APP_PID" 2>/dev/null; then
    log "ERROR: PID $APP_PID is still present."
    exit 1
fi

rm -f "$PID_FILE"
log "SUCCESS: $APP_NAME stopped; PID file removed."
notify SUCCESS "Signal Analysis API stopped" "App: $APP_NAME | PID: $APP_PID | Port: $PORT"
