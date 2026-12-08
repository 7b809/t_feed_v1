# Data Contract

All examples in this folder are invented dummy data.

## Current input (`input.json`)

| Field | Type | Meaning |
|---|---|---|
| `nifty_symbol` | string | Underlying index |
| `nifty_signal` | string/null | BULLISH or BEARISH |
| `nifty_price` | number/null | Index price |
| `nifty_time` | string/null | Signal timestamp |
| `atm_ce_symbol` | string/null | ATM call contract identifier |
| `atm_ce_signal` | string/null | Call direction |
| `atm_ce_price` | number/null | Call premium |
| `atm_ce_time` | string/null | Call timestamp |
| `atm_pe_symbol` | string/null | ATM put contract identifier |
| `atm_pe_signal` | string/null | Put direction |
| `atm_pe_price` | number/null | Put premium |
| `atm_pe_time` | string/null | Put timestamp |

The Python runner currently parses the input JSON but does not apply a dedicated input JSON Schema.

## Daily output (`schema.json`)

The root schema requires session date and expiry; NIFTY, CE, and PE symbols/signals/prices/timestamps; a plain-English conclusion; an integer score from 0 to 5; and a score string matching `^[0-5]/5$`.

Signal enums allow BULLISH, BEARISH, or null where defined. Output timestamps are described as ISO 8601 IST values. The schema does not cross-check that `score_display` numerically equals `condition_score`.

## Historical dataset

`modified_prompt.txt` references `record.date`, `analysis.CE.contract`, `analysis.CE.last_3_days_signals`, and the corresponding PE paths. It instructs the analyst to ignore null contracts or empty signal arrays.

There is no formal repository schema for `nifty_analysis_merged.json`. The sample historical fixture is illustrative; its top-level wrapper and signal item shape must be verified against a sanitized real dataset before integration.

## Safe use

Do not use these fixtures as production runtime data. Replace them with verified source data and validate the real historical structure before relying on it.
