# Public API filesystem-path protection

## Purpose

The application keeps using its existing absolute filesystem paths for local
storage, backup operations, and server-side diagnostics. Those paths must not
be disclosed in JSON responses returned to clients.

## Implementation

The shared core.response_sanitizer.sanitize_public_payload function runs at
the FastAPI response boundary for every JSON response, including internal and
external API routes.

It applies two protections:

- Path-bearing fields such as path, file_path, directory, source, and
  staging are reduced to safe names. A path field is returned as
  file_name; directory fields are returned as directory_name.
- Absolute filesystem paths embedded in error strings or other text are
  replaced with <server-path>/<basename>.

The existing external API broker-metadata sanitizer remains in place and runs
before the shared path sanitizer for /api/external/* responses.

## Behaviour

A persistence result that previously exposed:

    /home/ubuntu/TheProjects/novag7/sandbox_app/data/orders/2026-12-08.json

now exposes only:

    "file_name": "2026-12-08.json"

Backup source and staging values expose only their final directory names.

## Internal behaviour preserved

- Local file locations and directory configuration are unchanged.
- MongoDB persistence and file writes are unchanged.
- Server-side logging and exception tracebacks are unchanged.
- The sanitizer creates new response objects and does not mutate service data.

## Regression tests

Run the focused tests:

    PYTHONPATH=. python -m pytest -v tests/test_public_response_sanitizer.py tests/test_external_response_sanitizer.py

Then run the complete suite:

    PYTHONPATH=. python -m pytest -q
