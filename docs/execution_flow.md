# Execution Flow

## Original `run_analysis.py` path

1. Resolve project-root paths for the prompt, current input, historical dataset, output schema, session state, and output files.
2. Hash `prompt.txt` and `nifty_analysis_merged.json`.
3. Read `session_state.json`, if present, and compare its saved dataset hash.
4. If the session is invalid, load the prompt and historical JSON into a warm-up payload and invoke the external `agy` CLI.
5. Try to extract a conversation/session ID and save session state.
6. Read the selected input JSON; submit it with the main prompt, conversation arguments, JSON output mode, and `schema.json`.
7. On nonzero CLI exit, report the error and exit with that code.
8. Parse stdout as JSON and save the selected JSON output; otherwise save raw stdout to the selected text output.

## FastAPI queued path

1. `POST /api/v1/analysis` validates the same 12 signal input fields and persists a QUEUED job in SQLite.
2. The API returns HTTP 202 and a job ID without waiting for Antigravity.
3. A single FIFO background worker marks one job PROCESSING and writes its input to that job's own runtime directory.
4. The worker launches `run_analysis.py` as a subprocess with per-job input/output paths. The runner retains the existing prompt, historical-data warm-up, session checksum, conversation reuse, Antigravity CLI invocation, and output schema.
5. The worker validates the returned structured output against root `schema.json`, then persists COMPLETED plus the result, or FAILED plus an error.
6. REST polling and the job WebSocket expose status/result. WebSocket heartbeats do not control or extend the lifetime of the analysis process; disconnecting a client does not cancel the job.
7. On service restart, jobs left PROCESSING are returned to QUEUED and retried.

The queue is deliberately sequential because the current runner uses a shared Antigravity conversation in `session_state.json`. Run a single Uvicorn worker; an in-process queue is not a distributed queue.

## Main prompt scoring

The root `prompt.txt` asks the AI to assess five conditions: NIFTY directional alignment, opposing CE/PE signals, late-session confirmation, price/premium consistency, and range/close continuation. The Python runner does not independently calculate those conditions.

## Separate historical matching prompt

The root `modified_prompt.txt` describes matching current three-leg signals against historical CE/PE signal arrays, inspecting matching and following dates, summarizing patterns, and returning bias/confidence.

**This is not wired into either runner path:** `run_analysis.py` does not read or invoke `modified_prompt.txt`.

## Operational caveats

- Session reuse depends on external CLI conversation behaviour and conversation-ID extraction.
- The session checksum includes the main prompt and historical dataset, but excludes the schema and modified prompt.
- The FastAPI queue is process-local and must run with one Uvicorn worker.
- SQLite persists jobs/results. Jobs interrupted while PROCESSING are retried after restart, so a crash at the completion boundary can cause a duplicate Antigravity invocation.
- The service does not add a retention policy for old job records/directories.
