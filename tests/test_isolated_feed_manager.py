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
