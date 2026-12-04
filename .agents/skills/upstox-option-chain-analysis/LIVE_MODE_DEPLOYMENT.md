# AlgoApp V2 live collector and Antigravity MCP deployment

## Naming convention

- Git branch: `algocli_v2`
- Ubuntu project/clone directory on **both AWS servers**: `~/TheProjects/novag7/algoapp_v2`
- Keep the existing `algoapp` / `algocli_v1` checkout separate; do not overwrite it.
- Upstox access is read-only: market-data GET requests only. No order placement, modification or cancellation.

## 1. Clone on each AWS Ubuntu server

Run independently on AWS server 1 and AWS server 2:

```bash
mkdir -p ~/TheProjects/novag7
cd ~/TheProjects/novag7
git clone --branch algocli_v2 --single-branch https://github.com/7b809/t_feed_v1.git algoapp_v2
cd ~/TheProjects/novag7/algoapp_v2
```

If the directory already exists, update it deliberately rather than cloning over it:

```bash
cd ~/TheProjects/novag7/algoapp_v2
git fetch origin
git switch algocli_v2
git pull --ff-only origin algocli_v2
```

## 2. Environment and dependencies

Use each server's approved secret-management process. Never commit `.env` or tokens.

Required:
- `MONGO_URL`
- `UPSTOX_ACCESS_TOKEN` (optional if the repository MongoDB token manager supplies it)
- Existing token manager access to `UPSTOX_APP_V2.app_tokens`

Optional:
- `MARKET_DATA_DATABASE` (default `REAL_TIME_TRADING_SIGNAL`)
- `MARKET_SNAPSHOTS_COLLECTION` (default `market_option_chain_snapshots`)
- `MARKET_EVENTS_COLLECTION` (default `market_events`)
- `LIVE_INDEX` (default `NIFTY`)
- `LIVE_EXPIRY` (default `nearest`)
- `LIVE_SNAPSHOT_DIR` (default `data/option_chain_live` under repository root)
- `MARKET_EVENT_REFRESH_EVERY_MINUTES` (default `5`; configured event feeds are refreshed on this minute cadence, while market snapshots continue every collector run)
- `MARKET_EVENT_FEEDS_JSON` (optional scheduled-event JSON feeds)\n- `MARKET_EVENT_RSS_FEEDS_JSON` (optional official RSS feeds; RBI and SEBI defaults are enabled)\n- `MARKET_EVENT_INSTRUMENT_KEYS` (optional comma-separated Upstox instrument keys)\n- `MARKET_EVENT_GDELT_QUERIES_JSON` (optional GDELT query array)

Feed configuration shape (replace with an actual approved provider URL and its documented contract; this example is a placeholder, not a live source):

```json
[
  {"name": "approved-calendar", "url": "https://YOUR_APPROVED_PROVIDER/events.json"}
]
```

Scheduled JSON events require title, timezone-aware scheduled_at, timezone-aware source_timestamp and source_url. RBI/SEBI RSS feeds are enabled by default as breaking-news sources. Upstox News and GDELT are optional. NSE and MoSPI need source-specific configuration. Provider failures are isolated and reported separately.

Install dependencies in the project's virtual environment:

```bash
cd ~/TheProjects/novag7/algoapp_v2
source venv/bin/activate
python -m pip install -r .agents/skills/upstox-option-chain-analysis/requirements-live-mode.txt
```

If the venv is named `myenv`, activate that instead. The checkout folder name does not dictate the virtual-environment name.

## 3. Run one collection cycle

```bash
cd ~/TheProjects/novag7/algoapp_v2
source venv/bin/activate
python .agents/skills/upstox-option-chain-analysis/scripts/live_collector.py
```

The collector:
1. Uses the existing read-only Upstox option-chain fetcher and spot-validation path.
2. Calculates metrics with existing `analyze_rows`; it does not alter CALL_BIAS / PUT_BIAS / NO_CLEAR_EDGE scoring.
3. Calculates snapshot deltas only when index, expiry, instrument key and strike coverage match. Missing OI/IV values remain null.
4. Ingests only configured HTTPS event feeds. Event-feed failure is reported separately from market snapshot success.
5. Inserts an immutable MongoDB snapshot and writes a timestamped JSON file plus a convenience `*_latest.json` file under `data/option_chain_live/`.

## 4. Cron: Monday-Friday, 09:10-15:35 IST

Install on each server only if that server should collect. Two servers writing to the same MongoDB collection create separate timestamped snapshots; decide whether dual collection is intentional.

Create the log directory:

```bash
mkdir -p ~/TheProjects/novag7/algoapp_v2/logs
```

Add with `crontab -e`:

```cron
CRON_TZ=Asia/Kolkata
10-59 9 * * 1-5 flock -n /tmp/algoapp_v2_live_collector.lock /home/ubuntu/TheProjects/novag7/algoapp_v2/venv/bin/python /home/ubuntu/TheProjects/novag7/algoapp_v2/.agents/skills/upstox-option-chain-analysis/scripts/live_collector.py >> /home/ubuntu/TheProjects/novag7/algoapp_v2/logs/live_collector.log 2>&1
* 10-14 * * 1-5 flock -n /tmp/algoapp_v2_live_collector.lock /home/ubuntu/TheProjects/novag7/algoapp_v2/venv/bin/python /home/ubuntu/TheProjects/novag7/algoapp_v2/.agents/skills/upstox-option-chain-analysis/scripts/live_collector.py >> /home/ubuntu/TheProjects/novag7/algoapp_v2/logs/live_collector.log 2>&1
0-35 15 * * 1-5 flock -n /tmp/algoapp_v2_live_collector.lock /home/ubuntu/TheProjects/novag7/algoapp_v2/venv/bin/python /home/ubuntu/TheProjects/novag7/algoapp_v2/.agents/skills/upstox-option-chain-analysis/scripts/live_collector.py >> /home/ubuntu/TheProjects/novag7/algoapp_v2/logs/live_collector.log 2>&1
```

Adjust the Python executable if the venv path differs. Confirm the host's cron supports `CRON_TZ`; otherwise set the host timezone to Asia/Kolkata or use an equivalent systemd timer. This weekday schedule does not handle NSE holidays, special sessions or early closes; add an authoritative trading-calendar gate before calling it a production exchange calendar.

## 5. Antigravity MCP server

The MCP server exposes read-only tools:
- `get_latest_market_snapshot`
- `get_previous_market_snapshot`
- `get_market_snapshot_history`
- `get_live_event_radar`
- `get_past_events`
- `get_upcoming_events`
- `get_event_market_context`

Run with the repository venv:

```bash
cd ~/TheProjects/novag7/algoapp_v2/.agents/skills/upstox-option-chain-analysis
/home/ubuntu/TheProjects/novag7/algoapp_v2/venv/bin/python services/mcp_server.py
```

Configure Antigravity's MCP client to launch this command with the repository root as its working directory and the same environment variables. Grant the MCP identity only MongoDB read permissions on the event and snapshot collections. The collector separately needs insert/index permissions.

This design uses Antigravity to invoke the existing skill through MCP when triggered. Python collection is unattended; AI analysis remains agent-triggered until a model provider and credentials are deliberately configured.

## 6. Evidence and report rules

Every report statement must be labelled:
- `SOURCED_FACT`: provider/event data with source URL, source timestamp and verification state.
- `CALCULATED_METRIC`: reproducible arithmetic from compatible snapshots.
- `AI_INTERPRETATION`: reasoned explanation, not a sourced fact or causal proof.

Temporal association does not establish that an event caused a market move. Historical comparisons require matching index, expiry, instrument and strike coverage. Mark unavailable comparisons as unavailable. Do not estimate missing historical OI/IV. Include snapshot timestamps and spot-validation status in every report. Event impact is separate and must not modify the existing deterministic option decision.

## 7. Operational safety

- Never commit `.env`, tokens, credentials or generated market snapshots.
- Use only Upstox market-data GET requests; no order endpoints or order mutations.
- Monitor collector exit status, API freshness, MongoDB connectivity, event-feed failures and disk usage.
- Do not describe news as live until an approved provider is configured and source freshness is measured.
