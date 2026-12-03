import services.isolation_service as isolation_module
from services.isolation_service import IsolationService


class FakeFeed:
    def __init__(self, instruments):
        self.instruments = instruments
        self.subscribed = []

    def subscribe(self, keys):
        self.subscribed.extend(keys)

    def get_health(self):
        return {"instruments": self.instruments}


def test_snapshot_captures_both_fresh_option_prices():
    isolated_key = "NSE_FO|42753"
    opposite_key = "NSE_FO|42752"
    feed = FakeFeed({
        isolated_key: {"ltp": 151.8, "stale": False, "age_seconds": 0.2},
        opposite_key: {"ltp": 202.7, "stale": False, "age_seconds": 0.3},
    })
    service = IsolationService.__new__(IsolationService)

    snapshots = service._snapshot_option_ltps(feed, [isolated_key, opposite_key])

    assert set(feed.subscribed) == {isolated_key, opposite_key}
    assert snapshots[isolated_key] == (151.8, "feed_ltp")
    assert snapshots[opposite_key] == (202.7, "feed_ltp")


def test_snapshot_rejects_stale_or_non_positive_quotes(monkeypatch):
    monkeypatch.setattr(isolation_module, "ISOLATION_OPTION_LTP_WAIT_SECONDS", 0.0)
    isolated_key = "NSE_FO|42753"
    opposite_key = "NSE_FO|42752"
    feed = FakeFeed({
        isolated_key: {"ltp": 151.8, "stale": True, "age_seconds": 90},
        opposite_key: {"ltp": 0, "stale": False, "age_seconds": 0.1},
    })
    service = IsolationService.__new__(IsolationService)

    snapshots = service._snapshot_option_ltps(feed, [isolated_key, opposite_key])

    assert snapshots[isolated_key] == (None, "unavailable")
    assert snapshots[opposite_key] == (None, "unavailable")
