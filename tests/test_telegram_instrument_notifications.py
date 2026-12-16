from __future__ import annotations

from app.services.telegram_service import ProjectNotifier


class _FakeTelegram:
    def __init__(self):
        self.messages = []

    def send(self, message):
        self.messages.append(message)
        return True


def _notifier():
    notifier = ProjectNotifier.__new__(ProjectNotifier)
    notifier.app_name = "Real-Time Trading Signal"
    notifier.telegram = _FakeTelegram()
    return notifier


def test_instrument_refresh_started_notification():
    notifier = _notifier()
    notifier.notify_instrument_refresh_started(trigger="startup", job_id="job-123")
    message = notifier.telegram.messages[0]
    assert "Instrument Master — STARTED" in message
    assert "startup" in message
    assert "job-123" in message


def test_instrument_refresh_success_notification():
    notifier = _notifier()
    notifier.notify_instrument_refresh_success(
        trigger="scheduled",
        job_id="job-456",
        result={
            "instrument_count": 65000,
            "file_count": 120,
            "skipped_records": 3,
            "duration_seconds": 12.34,
        },
    )
    message = notifier.telegram.messages[0]
    assert "Instrument Master — SUCCESS" in message
    assert "65000" in message
    assert "120" in message
    assert "3" in message


def test_instrument_refresh_failed_notification():
    notifier = _notifier()
    notifier.notify_instrument_refresh_failed(
        trigger="manual",
        job_id="job-789",
        duration_seconds=2.5,
        error="<invalid> feed",
        retained_count=64000,
    )
    message = notifier.telegram.messages[0]
    assert "Instrument Master — FAILED" in message
    assert "64000" in message
    assert "&lt;invalid&gt; feed" in message
