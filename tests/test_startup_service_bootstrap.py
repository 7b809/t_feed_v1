from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.config import INDEX_METADATA
from app.services.supertrend_feed_service import SupertrendFeedService
from app.services import levels_service


@pytest.mark.asyncio
async def test_supertrend_bootstrap_uses_canonical_index_metadata(monkeypatch):
    service = SupertrendFeedService.__new__(SupertrendFeedService)
    service.config = SimpleNamespace(
        supertrend_enabled=True,
        supertrend_intervals_list=["1m"],
    )
    subscribed = []
    events = []

    async def subscribe(key, interval, *, seed_only=False):
        subscribed.append((key, interval, seed_only))

    async def warmup_all():
        events.append("warmup")

    async def start_live():
        events.append("live")

    monkeypatch.setattr(service, "subscribe", subscribe)
    monkeypatch.setattr(service, "warmup_all", warmup_all)
    monkeypatch.setattr(service, "start_live", start_live)

    await service.bootstrap()

    assert [item[0] for item in subscribed] == list(INDEX_METADATA)
    assert all(interval == "1m" and seed_only for _, interval, seed_only in subscribed)
    assert events == ["warmup", "live"]


def test_levels_startup_window_uses_central_market_session():
    config = SimpleNamespace(
        market_timezone="Asia/Kolkata",
        market_start_time="09:15",
        market_end_time="15:30",
        levels_compute_hour=9,
        levels_compute_minute=17,
    )
    service = levels_service.LevelsService.__new__(levels_service.LevelsService)
    service.config = config
    ist = timezone(timedelta(hours=5, minutes=30))

    assert service._is_in_startup_window(datetime(2026, 12, 17, 9, 20, tzinfo=ist))
    assert not service._is_in_startup_window(datetime(2026, 12, 17, 9, 16, tzinfo=ist))
    assert not service._is_in_startup_window(datetime(2026, 12, 17, 15, 30, tzinfo=ist))
