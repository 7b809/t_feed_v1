# Signal Analysis Documentation

All JSON examples in this folder contain synthetic dummy data only. They are not real market observations, verified historical records, forecasts, or trading advice.

## Project files

- `sample_input.json`: sample current NIFTY / ATM CE / ATM PE input, using the same field names as the root runner's `input.json`.
- `sample_output.json`: illustrative daily-analysis result shaped to the root `schema.json`.
- `sample_historical_dataset.json`: small illustrative fixture based on the nested paths mentioned by `modified_prompt.txt`. Its exact structure must be checked against a sanitized production dataset.
- `sample_historical_matching_output.json`: illustrative response shape requested by `modified_prompt.txt`.
- `data_contract.md`: field meanings, formats, and known validation gaps.
- `execution_flow.md`: current runner execution flow and the separate historical matching prompt.

## Current runner

From the project root, after configuring the external `agy` CLI and supplying the required root-level runtime files:

```bash
python3 run_analysis.py
```

The current runner expects root-level `prompt.txt`, `input.json`, `nifty_analysis_merged.json`, and `schema.json`. Documentation samples do not replace those runtime files.

## Important distinction

`run_analysis.py` uses `prompt.txt` and `schema.json`. It does not load or invoke `modified_prompt.txt`; the historical matching workflow is therefore documented as a separate intended workflow, not an active runner stage.
