#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")"
PID_FILE="consumer-agent.pid"
if [[ ! -f "$PID_FILE" ]]; then echo "Not running."; exit 0; fi
pid="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
  rm -f "$PID_FILE"; echo "Removed stale PID file."; exit 0
fi
kill "$pid"
for _ in {1..10}; do
  if ! kill -0 "$pid" 2>/dev/null; then
    rm -f "$PID_FILE"; echo "Stopped."; exit 0
  fi
  sleep 1
done
echo "Process $pid did not stop within 10 seconds."; exit 1
