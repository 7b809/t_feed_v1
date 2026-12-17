from datetime import datetime

from repositories import isolation_repository as repository


class FakeCollection:
    def __init__(self):
        self.calls = []
    def update_one(self, query, update, upsert):
        self.calls.append((query, update, upsert))
    def find_one(self, query):
        return {"_id": query["_id"], "workflow_status": "isolated"}


def test_record_event_uses_date_key_and_pushes_event(monkeypatch):
    collection = FakeCollection()
    monkeypatch.setattr(repository, "_collection", lambda: collection)
    now = datetime(2026, 12, 17, 9, 0)
    repository.record_event("2026-12-17", "ready", now, {"ok": True})
    query, update, upsert = collection.calls[0]
    assert query == {"_id": "2026-12-17"}
    assert update["$push"]["events"]["event"] == "ready"
    assert update["$push"]["events"]["details"] == {"ok": True}
    assert upsert is True


def test_update_daily_sets_fields_and_initializes_events(monkeypatch):
    collection = FakeCollection()
    monkeypatch.setattr(repository, "_collection", lambda: collection)
    now = datetime(2026, 12, 17, 9, 0)
    repository.update_daily("2026-12-17", {"workflow_status": "isolated"}, now)
    _, update, upsert = collection.calls[0]
    assert update["$set"]["workflow_status"] == "isolated"
    assert update["$setOnInsert"]["events"] == []
    assert upsert is True


def test_get_daily_queries_date_key(monkeypatch):
    collection = FakeCollection()
    monkeypatch.setattr(repository, "_collection", lambda: collection)
    assert repository.get_daily("2026-12-17")["workflow_status"] == "isolated"
