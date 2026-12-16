"""Architecture regression tests for the post-cleanup service set."""
from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_removed_indicator_modules_are_absent() -> None:
    removed = [
        "app/api/ema.py",
        "app/api/sr.py",
        "app/api/ws_catalog.py",
        "app/services/ema_calculator.py",
        "app/services/ema_feed_service.py",
        "app/services/ema_state_store.py",
        "app/services/sr_calculator.py",
        "app/services/sr_feed_service.py",
        "app/services/sr_state_store.py",
    ]
    assert all(not (ROOT / path).exists() for path in removed)


def test_application_routes_exclude_removed_feeds_and_keep_active_services() -> None:
    from app.main import app
    from app.api.supertrend import router as supertrend_router
    from app.api.xm_tradeedgepro import router as xm_tradeedgepro_router

    http_paths = set(app.openapi()["paths"])
    assert not any(
        path.startswith(("/api/v1/ema", "/api/v1/sr", "/api/v1/ws/catalog"))
        for path in http_paths
    )
    assert "/api/v1/levels/available" in http_paths
    assert "/api/v1/levels/refresh" in http_paths
    assert "/api/v1/supertrend/status" in http_paths
    assert "/api/v1/xm-tradeedgepro/status" in http_paths

    websocket_paths = {
        route.path
        for router in (supertrend_router, xm_tradeedgepro_router)
        for route in router.routes
        if hasattr(route, "path")
    }
    assert not any(path.startswith(("/ws/ema", "/ws/sr")) for path in websocket_paths)
    assert "/ws/supertrend/{instrument_key:path}" in websocket_paths
    assert "/ws/xm-tradeedgepro/multi" in websocket_paths


def test_shared_timestamp_utility_keeps_levels_and_supertrend_independent() -> None:
    from app.services.levels_service import LevelsService
    from app.services.supertrend_feed_service import SupertrendFeedService
    from app.utils.time_utils import parse_ts

    assert LevelsService is not None
    assert SupertrendFeedService is not None
    assert parse_ts("2026-12-16T09:15:00+05:30").isoformat() == "2026-12-16T09:15:00+05:30"


def test_root_dashboard_contains_pivot_levels_without_removed_ui() -> None:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert "Pivot Levels" in html
    assert "/api/v1/levels" in html
    assert not re.search(r"\bEMA\b|\bSR Levels\b|/api/v1/(?:ema|sr)|/ws/(?:ema|sr)", html, re.I)


def test_main_and_config_do_not_reference_removed_services() -> None:
    main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    config = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    scheduler = (ROOT / "app" / "scheduler" / "scheduler_service.py").read_text(encoding="utf-8")
    for source in (main, config, scheduler):
        assert not re.search(r"ema_feed_service|EmaFeedService|EmaStateStore|SrFeedService|SrStateStore|sr_feed_service|ema_live", source, re.I)
