# FastAPI Antigravity Analysis Service

## Why this service exists

The Antigravity CLI can take an unpredictable amount of time. The HTTP submission request therefore only creates a job and returns its ID; the analysis continues in a background worker after the request has ended. A WebSocket can observe progress, but the job does not depend on that socket remaining connected.

## Execution model

- One in-process worker consumes a FIFO queue, executing one Antigravity process at a time.
- This serialization protects the shared `session_state.json` conversation from overlapping jobs.
- Each job receives its own `.runtime/jobs/<job_id>/input.json` and output files.
- The existing `run_analysis.py` warm-up, prompt, historical dataset, conversation reuse, effort setting, CLI flags, and root `schema.json` remain the analysis engine.
- The runner now accepts optional input/output paths. Running `python3 run_analysis.py` without arguments retains the original file paths and behaviour.
- Job metadata and completed results are persisted in SQLite at `.runtime/jobs.sqlite3`.
- On API restart, interrupted PROCESSING jobs are returned to QUEUED and retried. This is at-least-once execution: if the server stopped after Antigravity completed but before the result was committed, that job can run again.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Service, queue, active job, and CLI availability |
| POST | `/api/v1/analysis` | Validate and enqueue a signal payload; returns HTTP 202 |
| GET | `/api/v1/analysis/{job_id}` | Read job status, error, or completed result |
| GET | `/api/v1/analysis/latest` | Read the most recently completed result |
| WS | `/ws/analysis/{job_id}` | Initial snapshot, processing heartbeats, and terminal result |

### Submit

Send the same 12 input fields documented in the root runner's data contract to `POST /api/v1/analysis`. `docs/sample_api_request.json` is a ready-to-submit synthetic example; unlike `sample_input.json`, it omits the documentation-only `_sample_notice` key. Unknown fields are rejected. Signal values must be `BULLISH`, `BEARISH`, or null.

The response contains `job_id`, `status_url`, and `websocket_url`. The API returns immediately with status `ACCEPTED`; the job may be QUEUED or PROCESSING by the time it is checked.

### WebSocket lifecycle

The socket sends an initial state, periodic keepalive messages, processing heartbeats, and then COMPLETED with the validated structured result or FAILED with an error. If the socket disconnects, processing continues. Reconnect to the same URL or poll the REST status endpoint.

## Install and run on Ubuntu

Run from the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Ensure the existing runtime prerequisites are present: `agy` is installed and authenticated for the service user, and root-level `prompt.txt`, `nifty_analysis_merged.json`, and `schema.json` are available.

Start with exactly one Uvicorn worker:

```bash
uvicorn api.main:app --host 0.0.0.0 --port 8000
```

Do not use multiple Uvicorn workers with this in-process queue. Multiple server processes would each create their own queue and worker and could execute Antigravity concurrently against the same conversation. For multi-process or multi-instance deployment, replace the in-process queue with a shared broker and distributed worker lock.

The runtime database and job directories are under `.runtime/` by default and are excluded from Git. Set `SIGNAL_RUNTIME_DIR` to move them. Set `SIGNAL_HEARTBEAT_SECONDS` to change processing heartbeat frequency (minimum five seconds).

## Reverse proxy note

For Nginx, enable WebSocket upgrade forwarding and use a proxy read timeout longer than the desired idle period. The application sends JSON keepalives every 20 seconds, so a normal proxy idle timeout should not expire during a healthy connection. The analysis job itself is independent of Nginx and the WebSocket.

## Operational limitations

- The queue is process-local and designed for a single Uvicorn worker on one host.
- Jobs/results are persisted, but there is no retention/cleanup policy yet.
- A restarted service retries jobs left PROCESSING; this avoids silently losing them but can repeat an Antigravity call.
- The API does not expose arbitrary Antigravity CLI arguments or client-provided prompts.
- Install the requirements in the same Python environment used to launch Uvicorn. The external `agy` executable must also be available on that service user's PATH.
