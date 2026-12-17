import threading
from types import SimpleNamespace

from services import websocket_feed_service as service


def test_start_for_isolation_launches_two_workers_per_available_instrument(monkeypatch):
    manager = service.WebSocketFeedManager()
    class FakeThread:
        def __init__(self, target, args, name, daemon):
            self.target, self.args, self.name, self.daemon = target, args, name, daemon
            self.started = False
        def start(self): self.started = True
        def is_alive(self): return self.started
        def join(self, timeout): pass
    monkeypatch.setattr(service.threading, "Thread", FakeThread)
    monkeypatch.setattr(service, "get_symbol_storage", lambda symbol, key: SimpleNamespace(path=f"{symbol}.json"))
    isolation = {"instruments": {
        "CE": {"trading_symbol": "NIFTY 25700 CE", "instrument_key": "NSE_FO|CE"},
        "PE": {"trading_symbol": "NIFTY 25700 PE", "instrument_key": "NSE_FO|PE"},
    }}
    workers = manager.start_for_isolation(isolation)
    assert len(workers) == 6
    assert len(manager._workers) == 6
    assert all(thread.started for thread, _ in manager._workers.values())
    manager.stop_all()


def test_start_for_isolation_is_idempotent_for_live_workers(monkeypatch):
    manager = service.WebSocketFeedManager()
    class FakeThread:
        def __init__(self, **kwargs): self.started = False
        def start(self): self.started = True
        def is_alive(self): return self.started
        def join(self, timeout): pass
    monkeypatch.setattr(service.threading, "Thread", FakeThread)
    monkeypatch.setattr(service, "get_symbol_storage", lambda *args: SimpleNamespace(path="x"))
    isolation = {"instruments": {}}
    first = manager.start_for_isolation(isolation)
    second = manager.start_for_isolation(isolation)
    assert len(first) == len(second) == 2
    assert len(manager._workers) == 2
    manager.stop_all()


def test_ready_notification_is_sent_once_after_success(monkeypatch):
    manager = service.WebSocketFeedManager()
    calls = []
    class Telegram:
        def send_feed_ready(self, *args): calls.append(args)
    monkeypatch.setattr(service, "datetime", service.datetime)
    monkeypatch.setattr("services.telegram_service.TelegramService", Telegram)
    worker_key = "xm_tradeedgepro:NSE_INDEX|Nifty 50"
    args = (worker_key, "xm_tradeedgepro", "NIFTY", "NSE_INDEX|Nifty 50")
    manager._notify_ready_once(*args)
    manager._notify_ready_once(*args)
    assert len(calls) == 1


def test_stop_all_sets_worker_stop_events_and_clears_registry():
    manager = service.WebSocketFeedManager()
    event = threading.Event()
    class FakeThread:
        def join(self, timeout): pass
        def is_alive(self): return False
    manager._workers["test"] = (FakeThread(), event)
    manager.stop_all()
    assert event.is_set()
    assert manager._workers == {}
    assert manager._ready_notified == set()
