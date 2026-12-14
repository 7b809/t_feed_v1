from unittest.mock import Mock

import requests

from services.telegram_service import TelegramService


def _configured_service():
    service = TelegramService()
    service.enabled = True
    service.bot_token = "test-token"
    service.chat_id = "test-chat"
    return service


def test_send_message_retries_connection_error_once(monkeypatch):
    service = _configured_service()
    post = Mock(side_effect=[
        requests.exceptions.ConnectionError("temporary connection failure"),
        Mock(status_code=200, raise_for_status=Mock()),
    ])
    monkeypatch.setattr("services.telegram_service.requests.post", post)
    monkeypatch.setattr("services.telegram_service.time.sleep", lambda _: None)

    assert service.send_message("title", "body") is True
    assert post.call_count == 2


def test_send_message_returns_false_after_second_connection_failure(monkeypatch):
    service = _configured_service()
    post = Mock(side_effect=requests.exceptions.ConnectionError("unavailable"))
    monkeypatch.setattr("services.telegram_service.requests.post", post)
    monkeypatch.setattr("services.telegram_service.time.sleep", lambda _: None)

    assert service.send_message("title", "body") is False
    assert post.call_count == 2
