# Event calendar and market snapshot foundation

This branch adds two data foundations. It does not change the existing deterministic option-decision scoring.

## 1. Event calendar collector

The collector accepts explicitly configured JSON feeds. It does not assume that a news headline is a scheduled event and does not ship fabricated calendar entries or guessed source URLs.

Configure environment variables in the existing runtime environment:

- `MONGO_URL`: MongoDB connection string (required).
- `MARKET_DATA_DATABASE`: database name (default: `REAL_TIME_TRADING_SIGNAL`).
- `MARKET_EVENTS_COLLECTION`: collection name (default: `market_events`).
- `MARKET_EVENT_FEEDS_JSON`: JSON array of HTTPS feed definitions, e.g. `[{"name":"official-calendar","url":"https://YOUR-CONFIGURED-SOURCE/events.json"}]`.

Each configured endpoint must return either a JSON list or `{"events": [...]}`. Each event must contain:

- `title`
- `scheduled_at`: ISO-8601 timestamp with timezone
- `source_timestamp`: ISO-8601 publication/update timestamp with timezone
- `source_url`: HTTP(S) URL to the originating event/source

Optional fields: `category`, `country`, `affected_indices`, `status`, `source_status`, `verification_state`, `importance`, and `expected_impact`.

The default verification state is `source_attributed`, not `independently_verified`. The collector never upgrades verification itself. Missing URLs or timestamps cause the event to be rejected. Event deduplication uses normalized title plus scheduled calendar date; duplicates are counted and not overwritten. Event documents carry their source/feed URLs and capture timestamp.

Run:

```bash
python .agents/skills/upstox-option-chain-analysis/scripts/collect_event_calendar.py
```

## 2. Immutable Upstox snapshot archiver

The archiver reuses the skill's existing token manager, option-contract/option-chain GET calls and V3 spot validation. All HTTP is performed through the existing `requests` implementation and remains GET-only. It does not call any order endpoint.

Run one snapshot:

```bash
python .agents/skills/upstox-option-chain-analysis/scripts/archive_market_snapshot.py --index NIFTY --expiry nearest
```

Optional environment variables:

- `MARKET_DATA_DATABASE`: default `REAL_TIME_TRADING_SIGNAL`.
- `MARKET_SNAPSHOTS_COLLECTION`: default `market_option_chain_snapshots`.

Each document stores index, instrument, resolved expiry, UTC capture time, spot, the normalized strike rows, spot-validation result, calculated metrics, option totals, levels, data-quality warnings, schema version and provenance. It preserves missing OI/IV as null. Snapshots are insert-only: the service exposes no update/upsert operation. MongoDB indexes support unique snapshot hashes and index/expiry/time retrieval.

## 3. Historical comparison safeguards

Only compare snapshots when index, instrument key, expiry and exact strike-range descriptor match. The compatibility helper intentionally rejects a changed expiry or changed strike coverage. Missing OI/IV remains unavailable; it is not interpolated or presented as observed historical data.

## 4. Current limitations

- No event feed is preconfigured. Add only trusted official calendar endpoints to `MARKET_EVENT_FEEDS_JSON`; do not use guessed URLs.
- The event feed contract requires source-provided event and publication timestamps. Unsupported feed formats must be adapted explicitly rather than silently guessed.
- The first archiver stores one snapshot per invocation. Scheduling/recurring collection is a separate deployment step.
- This phase archives option-chain and spot snapshots; it does not yet produce event/chain causality claims or alter `CALL_BIAS`/`PUT_BIAS` scoring.

## 5. Unit tests

Run the new isolated tests from the repository root:

```bash
python -m unittest discover \
  -s .agents/skills/upstox-option-chain-analysis/tests \
  -p 'test_*.py' -v
```

The tests use in-memory collection doubles; they do not call Upstox or MongoDB.
