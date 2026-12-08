"""Regression tests for public filesystem-path sanitization."""
from __future__ import annotations

import asyncio
import json

from starlette.requests import Request
from starlette.responses import StreamingResponse

from core.response_sanitizer import sanitize_public_payload
from main import sanitize_external_api_responses


def test_persistence_path_is_returned_as_safe_file_name_without_mutation():
    payload = {
        "persistence": {
            "local_saved": True,
            "mongo_saved": True,
            "path": "/home/ubuntu/TheProjects/novag7/sandbox_app/data/orders/2026-12-08.json",
        }
    }

    sanitized = sanitize_public_payload(payload)

    assert sanitized == {
        "persistence": {
            "local_saved": True,
            "mongo_saved": True,
            "file_name": "2026-12-08.json",
        }
    }
    assert "path" in payload["persistence"]


def test_backup_source_and_staging_paths_are_reduced_to_directory_names():
    payload = {
        "source": "/home/ubuntu/TheProjects/novag7/sandbox_app/data",
        "staging": "/home/ubuntu/TheProjects/novag7/sandbox_app/data/mega_staging",
    }

    assert sanitize_public_payload(payload) == {
        "source": "data",
        "staging": "mega_staging",
    }


def test_absolute_paths_embedded_in_error_strings_are_redacted():
    payload = {
        "error": (
            "Could not open /home/ubuntu/TheProjects/novag7/sandbox_app/"
            "data/orders/2026-12-08.json"
        )
    }

    sanitized = sanitize_public_payload(payload)

    assert "/home/ubuntu" not in sanitized["error"]
    assert "sandbox_app" not in sanitized["error"]
    assert "2026-12-08.json" in sanitized["error"]
    assert "<server-path>/" in sanitized["error"]


def test_windows_paths_embedded_in_error_strings_are_redacted():
    payload = {
        "error": r"Permission denied: C:\Users\ubuntu\projects\trade-app\data\orders.json"
    }

    sanitized = sanitize_public_payload(payload)

    assert "C:\\" not in sanitized["error"]
    assert "Users" not in sanitized["error"]
    assert "orders.json" in sanitized["error"]


def test_relative_filesystem_path_fields_are_reduced_to_file_names():
    assert sanitize_public_payload(
        {"path": "data/orders/2026-12-08.json"}
    ) == {"file_name": "2026-12-08.json"}


def test_urls_and_api_route_paths_are_not_treated_as_filesystem_paths():
    payload = {
        "path": "/api/v1/orders/history",
        "url": "https://example.com/api/v1/orders",
    }

    assert sanitize_public_payload(payload) == payload


def _run_response_middleware(path: str, payload: dict):
    async def run():
        request = Request({
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": b"",
            "root_path": "",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        })

        async def body_iterator():
            yield json.dumps(payload).encode("utf-8")

        async def call_next(_request):
            return StreamingResponse(body_iterator(), media_type="application/json")

        return await sanitize_external_api_responses(request, call_next)

    return asyncio.run(run())


def test_middleware_sanitizes_internal_json_responses_too():
    response = _run_response_middleware(
        "/api/v1/orders/place",
        {"persistence": {"path": "/home/ubuntu/project/data/orders.json"}},
    )

    payload = json.loads(response.body)

    assert payload["persistence"] == {"file_name": "orders.json"}
    assert "/home/ubuntu" not in response.body.decode("utf-8")


def test_middleware_keeps_external_broker_sanitization_and_path_sanitization():
    response = _run_response_middleware(
        "/api/external/v1/orders/place",
        {
            "persistence": {"path": "/home/ubuntu/project/data/orders.json"},
            "broker_response": {"data": {"placed_by": "private", "order_ids": ["123"]}},
        },
    )

    payload = json.loads(response.body)

    assert payload["persistence"] == {"file_name": "orders.json"}
    assert payload["broker_response"]["data"] == {"order_ids": ["123"]}
    assert "/home/ubuntu" not in response.body.decode("utf-8")
