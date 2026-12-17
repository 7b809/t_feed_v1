from types import SimpleNamespace

import pytest

from services import telegram_service as service


def test_telegram_requires_credentials(monkeypatch):
    monkeypatch.setattr(service, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(service, "TELEGRAM_CHAT_ID", "chat")
    with pytest.raises(RuntimeError, match="must be configured"):
        service.TelegramService()


def test_send_message_posts_expected_payload(monkeypatch):
    monkeypatch.setattr(service, "TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setattr(service, "TELEGRAM_CHAT_ID", "chat-id")
    calls = {}
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"ok": True}
    def post(url, data, timeout):
        calls.update(url=url, data=data, timeout=timeout)
        return Response()
    monkeypatch.setattr(service.httpx, "post", post)
    service.TelegramService().send_message("hello")
    assert calls["url"].endswith("/sendMessage")
    assert calls["data"]["chat_id"] == "chat-id"
    assert calls["data"]["text"] == "hello"


def test_send_message_raises_when_telegram_returns_not_ok(monkeypatch):
    monkeypatch.setattr(service, "TELEGRAM_BOT_TOKEN", "bot")
    monkeypatch.setattr(service, "TELEGRAM_CHAT_ID", "chat")
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"ok": False, "description": "bad request"}
    monkeypatch.setattr(service.httpx, "post", lambda *a, **k: Response())
    with pytest.raises(RuntimeError, match="sendMessage failed"):
        service.TelegramService().send_message("hello")


def test_feed_ready_message_includes_instrument_identity(monkeypatch):
    monkeypatch.setattr(service, "TELEGRAM_BOT_TOKEN", "bot")
    monkeypatch.setattr(service, "TELEGRAM_CHAT_ID", "chat")
    sent = []
    instance = service.TelegramService()
    monkeypatch.setattr(instance, "send_message", sent.append)
    instance.send_feed_ready("supertrend", "NIFTY 25700 CE", "NSE_FO|1")
    assert "Supertrend 1-minute" in sent[0]
    assert "NIFTY 25700 CE" in sent[0]
    assert "NSE_FO|1" in sent[0]
