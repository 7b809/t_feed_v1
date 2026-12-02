from __future__ import annotations

import requests

from core import telegram_notifier
from services import isolation_telegram_service


class _Response:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError("telegram request failed", response=self)


def test_markdown_parse_error_retries_as_plain_text(monkeypatch, caplog):
    monkeypatch.setattr(telegram_notifier, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(telegram_notifier, "TELEGRAM_BOT_TOKEN", "secret-test-token")
    monkeypatch.setattr(telegram_notifier, "TELEGRAM_CHAT_ID", "chat")
    sent = []

    def fake_post(url, json, timeout):
        sent.append((url, dict(json)))
        if "parse_mode" in json:
            return _Response(400, "{'description': \"Bad Request: can't parse entities\"}")
        return _Response()

    monkeypatch.setattr(telegram_notifier.requests, "post", fake_post)
    assert telegram_notifier.send_telegram_message("unsafe_markdown_value") is True
    assert len(sent) == 2
    assert sent[0][1]["parse_mode"] == "Markdown"
    assert "parse_mode" not in sent[1][1]
    assert "secret-test-token" not in caplog.text


def test_html_parse_error_retries_as_plain_text_without_token_in_error_log(monkeypatch, caplog):
    monkeypatch.setattr(isolation_telegram_service, "TELEGRAM_BOT_TOKEN", "secret-html-token")
    sent = []

    def fake_post(url, json, timeout):
        sent.append((url, dict(json)))
        if "parse_mode" in json:
            return _Response(400, "{'description': \"Bad Request: can't parse entities\"}")
        return _Response()

    monkeypatch.setattr(isolation_telegram_service.requests, "post", fake_post)
    assert isolation_telegram_service._post_html("chat", "<b>bad & invalid</b>", "test") is True
    assert len(sent) == 2
    assert "parse_mode" not in sent[1][1]
    assert sent[1][1]["text"] == "bad & invalid"
    assert "secret-html-token" not in caplog.text
