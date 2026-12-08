# Signal Analysis Documentation

All JSON examples in this folder contain synthetic dummy data only. They are not real market observations, verified historical records, forecasts, or trading advice.

## Project files

- `sample_input.json`: sample current NIFTY / ATM CE / ATM PE input.
- `sample_output.json`: illustrative daily-analysis result shaped to the root `schema.json`.
- `sample_historical_dataset.json`: small illustrative historical fixture; verify it against a sanitized production dataset before use.
- `sample_historical_matching_output.json`: illustrative response shape requested by `modified_prompt.txt`.
- `data_contract.md`: input/output field meanings and validation notes.
- `execution_flow.md`: original runner execution flow and separate historical matching prompt.
- `fastapi_service.md`: queued FastAPI service, endpoints, installation, and deployment notes.

## Run the original CLI runner

From the project root, after configuring the external `agy` CLI and supplying the required root-level runtime files:

```bash
python3 run_analysis.py
```

The runner expects root-level `prompt.txt`, `input.json`, `nifty_analysis_merged.json`, and `schema.json`. Documentation samples do not replace those runtime files.

## Run the FastAPI service

Install `requirements.txt` and start one Uvicorn worker:

```bash
uvicorn api.main:app --host 0.0.0.0 --port 8000
```

See [fastapi_service.md](fastapi_service.md) before deploying. The API queues jobs sequentially so the shared Antigravity conversation is never intentionally used by concurrent jobs.

## Important distinction

`run_analysis.py` uses `prompt.txt` and `schema.json`. It does not load or invoke `modified_prompt.txt`; the historical matching workflow remains separate and is not silently added by the API.
