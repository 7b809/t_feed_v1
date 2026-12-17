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



def test_mandatory_index_snapshot_validation_requires_every_index_and_interval(tmp_path):
    from types import SimpleNamespace

    from app.config import INDEX_METADATA, settings
    from app.main import _validate_mandatory_index_snapshots
    from app.services.supertrend_state_store import SupertrendStateStore
    from app.services.xm_tradeedgepro_state_store import XmTradeEdgeProStateStore

    config = SimpleNamespace(
        xm_tradeedgepro_state_path=tmp_path / "xm_tradeedgepro",
        supertrend_state_path=tmp_path / "supertrend",
    )
    xm_store = XmTradeEdgeProStateStore(config)
    supertrend_store = SupertrendStateStore(config)

    for key, meta in INDEX_METADATA.items():
        xm_path = xm_store.state_file(key, dict(meta))
        xm_path.parent.mkdir(parents=True, exist_ok=True)
        xm_path.write_text("{}", encoding="utf-8")
        for interval in settings.supertrend_intervals_list:
            st_path = supertrend_store.state_file(key, dict(meta), interval)
            st_path.parent.mkdir(parents=True, exist_ok=True)
            st_path.write_text("{}", encoding="utf-8")

    _validate_mandatory_index_snapshots(xm_store, supertrend_store)

    missing = supertrend_store.state_file(
        next(iter(INDEX_METADATA)),
        dict(next(iter(INDEX_METADATA.values()))),
        settings.supertrend_intervals_list[0],
    )
    missing.unlink()
    with pytest.raises(RuntimeError, match="Mandatory Supertrend index snapshot missing"):
        _validate_mandatory_index_snapshots(xm_store, supertrend_store)


def test_startup_option_chain_recovery_is_due_only_after_selection_time():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.main import _startup_option_chain_recovery_due
    from app.config import settings

    zone = ZoneInfo(settings.market_timezone)
    due = datetime(
        2026, 12, 17,
        settings.option_chain_selection_hour,
        settings.option_chain_selection_minute,
        settings.option_chain_selection_second,
        tzinfo=zone,
    )
    before = due.replace(second=max(0, due.second - 1))
    weekend = due.replace(day=19)

    assert _startup_option_chain_recovery_due(due)
    assert not _startup_option_chain_recovery_due(before)
    assert not _startup_option_chain_recovery_due(weekend)


def test_mandatory_option_chain_validation_requires_both_output_sets(tmp_path):
    from types import SimpleNamespace

    from app.main import _validate_mandatory_option_chain_outputs

    xm_dir = tmp_path / "xm" / "20261217"
    st_dir = tmp_path / "supertrend" / "20261217"
    xm_dir.mkdir(parents=True)
    st_dir.mkdir(parents=True)
    (xm_dir / "meta_data.json").write_text("{}", encoding="utf-8")
    for index in range(2):
        (xm_dir / f"option_{index}.json").write_text("{}", encoding="utf-8")
        (st_dir / f"option_{index}.json").write_text("{}", encoding="utf-8")

    service = SimpleNamespace(day_dir=xm_dir, supertrend_day_dir=st_dir)
    result = {
        "status": "success", "trade_date": "2026-12-17",
        "selected_count": 2, "processed_count": 2, "failed_count": 0,
    }
    _validate_mandatory_option_chain_outputs(service, result)

    (st_dir / "option_1.json").unlink()
    with pytest.raises(RuntimeError, match="Mandatory option-chain file validation failed"):
        _validate_mandatory_option_chain_outputs(service, result)
