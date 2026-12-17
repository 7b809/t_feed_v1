from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from services import readiness_service as service


class FixedDateTime:
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 17, 9, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def test_readiness_passes_when_all_dependencies_are_ready(monkeypatch):
    monkeypatch.setattr(service, "datetime", FixedDateTime)
    monkeypatch.setattr(service, "get_mongo_db", lambda: SimpleNamespace(command=lambda name: {"ok": 1}))
    monkeypatch.setattr(service, "fetch_access_token", lambda: "token")
    monkeypatch.setattr(service, "validate_access_token", lambda token: True)
    notifications = []
    class Telegram:
        def validate(self): return {"id": 1}
        def send_readiness(self, checks, ready, timestamp):
            notifications.append((checks.copy(), ready, timestamp))
    monkeypatch.setattr(service, "TelegramService", Telegram)
    updates, events = [], []
    monkeypatch.setattr(service, "update_daily", lambda *args: updates.append(args))
    monkeypatch.setattr(service, "record_event", lambda *args: events.append(args))
    result = service.run_readiness_check()
    assert result["ready"] is True
    assert all(result["checks"].values())
    assert len(updates) == len(events) == 1
    assert notifications[0][1] is True


def test_readiness_failure_is_recorded_and_notification_attempted(monkeypatch):
    monkeypatch.setattr(service, "datetime", FixedDateTime)
    monkeypatch.setattr(service, "get_mongo_db", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(service, "fetch_access_token", lambda: (_ for _ in ()).throw(RuntimeError("no token")))
    class Telegram:
        def validate(self): return {}
        def send_readiness(self, checks, ready, timestamp): raise RuntimeError("telegram send failed")
    monkeypatch.setattr(service, "TelegramService", Telegram)
    updates, events = [], []
    monkeypatch.setattr(service, "update_daily", lambda *args: updates.append(args))
    monkeypatch.setattr(service, "record_event", lambda *args: events.append(args))
    result = service.run_readiness_check()
    assert result["ready"] is False
    assert result["checks"]["mongodb"] is False
    assert result["checks"]["upstox_token"] is False
    assert result["checks"]["telegram_notification"] is False
    assert updates and events
