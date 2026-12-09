from datetime import datetime
from zoneinfo import ZoneInfo

from services.isolated_feed_manager import _session_closed

IST = ZoneInfo("Asia/Kolkata")


def test_isolated_supertrend_workers_stop_at_market_close():
    assert _session_closed(datetime(2026, 12, 2, 15, 30, tzinfo=IST), "2026-12-02")
    assert _session_closed(datetime(2026, 12, 2, 15, 45, tzinfo=IST), "2026-12-02")
    assert not _session_closed(datetime(2026, 12, 2, 15, 29, 59, tzinfo=IST), "2026-12-02")


def test_isolated_supertrend_worker_does_not_run_on_a_later_trade_date():
    assert _session_closed(datetime(2026, 12, 3, 9, 20, tzinfo=IST), "2026-12-02")


def test_market_feed_listener_dispatches_actual_ticks_once_per_pending_instrument(monkeypatch):
    import asyncio
    from jobs import daily_refresh
    from services.isolated_feed_manager import IsolatedFeedManager

    class FakeFeed:
        def __init__(self):
            self.listener = None
            self.removed = []
            self.subscribed = []
        def subscribe(self, keys):
            self.subscribed.extend(keys)
            return list(keys)
        def get_health(self):
            return {"running": True, "instruments": {
                "NSE_FO|111": {"stale": False},
                "NSE_FO|222": {"stale": False},
            }}
        def add_message_listener(self, callback):
            self.listener = callback
        def remove_message_listener(self, callback):
            self.removed.append(callback)
        def get_health(self):
            return {"instruments": {"NSE_FO|111": {
                "stale": False, "age_seconds": 0.1, "last_recv": "2026-12-08T10:00:00"
            }}}
        def get_ltp(self, key):
            return 50.0

    class FakeLoop:
        def is_running(self):
            return True

    class FakeFuture:
        def add_done_callback(self, callback):
            callback(self)
        def result(self):
            return None

    feed = FakeFeed()
    manager = IsolatedFeedManager()
    manager._loop = FakeLoop()
    scheduled = []
    monkeypatch.setattr(daily_refresh, "get_feed_service", lambda: feed)
    def schedule(coro, loop):
        scheduled.append(True)
        coro.close()
        return FakeFuture()
    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", schedule)

    record = {
        "trade_date_ist": "2026-12-08",
        "isolation_id": "2026-12-08__NSE_FO|111",
        "instrument_key": "NSE_FO|111",
        "opposite_leg": {"instrument_key": "NSE_FO|222"},
    }
    manager._attach_market_tick_listener(record, record["isolation_id"])
    assert feed.listener is not None
    assert feed.subscribed == ["NSE_FO|111", "NSE_FO|222"]
    feed.listener({"NSE_FO|111": {"ltpc": {"ltp": 50.0}}})
    feed.listener({"NSE_FO|111": {"ltpc": {"ltp": 51.0}}})
    assert len(scheduled) == 1
    manager._detach_market_tick_listener()
    assert feed.removed == [feed.listener]


def test_market_tick_listener_detaches_previous_isolation_before_replacing(monkeypatch):
    from jobs import daily_refresh
    from services.isolated_feed_manager import IsolatedFeedManager

    class FakeFeed:
        def __init__(self):
            self.listeners = []
            self.removed = []
            self.subscribed = []
        def subscribe(self, keys):
            self.subscribed.extend(keys)
            return list(keys)
        def get_health(self):
            return {"running": True, "instruments": {
                key: {"stale": False}
                for key in self.subscribed
            }}
        def add_message_listener(self, callback):
            self.listeners.append(callback)
        def remove_message_listener(self, callback):
            self.removed.append(callback)

    feed = FakeFeed()
    manager = IsolatedFeedManager()
    monkeypatch.setattr(daily_refresh, "get_feed_service", lambda: feed)
    first = {"instrument_key": "NSE_FO|111", "opposite_leg": {"instrument_key": "NSE_FO|112"}}
    second = {"instrument_key": "NSE_FO|221", "opposite_leg": {"instrument_key": "NSE_FO|222"}}
    manager._attach_market_tick_listener(first, "iso-1")
    old_listener = manager._market_listener
    manager._attach_market_tick_listener(second, "iso-2")
    assert old_listener in feed.removed
    assert manager._market_listener_isolation_id == "iso-2"


def test_supertrend_jsonl_file_is_created_before_first_frame(tmp_path):
    from services.isolated_feed_manager import IsolatedFeedManager

    manager = IsolatedFeedManager()
    manager.root = tmp_path
    path = manager._file_path(
        "2026-12-08", "isolated", "NSE_FO|111", "supertrend", interval="1m"
    )
    assert path.is_file()
    assert path.read_text(encoding="utf-8") == ""
