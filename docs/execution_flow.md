# Execution Flow

## Current `run_analysis.py` path

1. Resolve project-root paths for the prompt, current input, historical dataset, output schema, session state, and output files.
2. Hash `prompt.txt` and `nifty_analysis_merged.json`.
3. Read `session_state.json`, if present, and compare its saved dataset hash.
4. If the session is invalid, load the prompt and historical JSON into a warm-up payload and invoke the external `agy` CLI.
5. Try to extract a conversation/session ID and save session state.
6. Read `input.json`; submit it with the main prompt, conversation arguments, JSON output mode, and `schema.json`.
7. On nonzero CLI exit, print the error and exit with that code.
8. Parse stdout as JSON and save `last_response.json`; otherwise save raw stdout to `last_response.txt`.

## Main prompt scoring

The root `prompt.txt` asks the AI to assess five conditions: NIFTY directional alignment, opposing CE/PE signals, late-session confirmation, price/premium consistency, and range/close continuation. The AI is asked to return the count as a score out of five. The Python runner does not independently calculate those conditions.

## Separate historical matching prompt

The root `modified_prompt.txt` describes matching current three-leg signals against historical CE/PE signal arrays, inspecting matching and following dates, summarizing patterns, and returning bias/confidence.

**This is not wired into the current runner:** `run_analysis.py` does not read or invoke `modified_prompt.txt`.

## Current code-level caveats

- The session checksum includes the main prompt and historical dataset, but excludes the schema and modified prompt.
- Session reuse depends on the external CLI conversation behavior and conversation-ID extraction.
- The Python code parses JSON but does not independently validate it against the JSON Schema.
- Shared session/output files have no explicit process lock.
- The historical matching prompt has no dedicated output schema file.

These are observations about repository code, not claims of independently verified live execution.
