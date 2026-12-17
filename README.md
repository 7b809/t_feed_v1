# Consumer Agent

Clean infrastructure baseline. This branch intentionally contains no legacy business workflows. New business rules, processing pipelines, background jobs, and integrations must be introduced in separately scoped changes.

## Included
- FastAPI app and process health endpoint
- Environment-backed configuration
- Centralized console and rotating-file logging
- Thread-safe MongoDB client lifecycle
- Upstox access-token retrieval and optional profile validation
- Linux and Windows launch scripts that do not delete runtime data

## Explicitly excluded
Legacy isolation logic, Supertrend analysis, option selection, OR/pivot calculations, sandbox orders, Telegram notification workflows, MEGA backups, and legacy scheduled jobs.

## Setup

Linux:
```bash
python3 -m venv myenv
source myenv/bin/activate
pip install -r requirements.txt
cp .env.example .env
./start.sh
```

Windows:
```bat
python -m venv myenv
myenv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
run.bat
```

Configure local settings in `.env`. Never commit credentials or access tokens.

## Endpoints
- `GET /` — application identity and status
- `GET /health` — process-level health check

Health does not imply MongoDB or Upstox connectivity.

## Structure
```text
api/              HTTP routes
core/             config and infrastructure
jobs/             reserved for new jobs
models/           reserved for new models
repositories/     reserved for new persistence code
services/         reserved for new business logic
tests/            new tests
main.py           FastAPI entry point
scheduler.py      empty scheduler lifecycle placeholder
```

Configuration is loaded at process startup; restart after changing environment variables.
