from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from importlib import import_module

scheduler_module = import_module("scheduler")

def _fake_scheduler(monkeypatch, captured):
    class FakeScheduler:
        running = False
        def __init__(self, **kwargs): self.jobs = []
        def add_job(self, func, trigger, args, id, replace_existing, **kwargs):
            self.jobs.append((trigger, args, id, replace_existing))
        def start(self):
            self.running = True
            captured["jobs"] = self.jobs
    class FakeCron:
        def __init__(self, **kwargs): self.kwargs = kwargs
    monkeypatch.setattr(scheduler_module, "BackgroundScheduler", FakeScheduler)
    monkeypatch.setattr(scheduler_module, "CronTrigger", FakeCron)

def test_start_scheduler_registers_weekday_jobs(monkeypatch):
    captured = {}
    _fake_scheduler(monkeypatch, captured)
    monkeypatch.setattr(scheduler_module, "_scheduler", None)
    monkeypatch.setattr(scheduler_module, "MEGA_ENABLED", False)
    scheduler_module.start_scheduler()
    jobs = captured["jobs"]
    assert [job[2] for job in jobs] == ["daily_readiness", "nifty_ohlc", "nifty_isolation", "minute_candles"]
    assert [job[0].kwargs["hour"] for job in jobs[:3]] == [9, 9, 9]
    assert [job[0].kwargs["minute"] for job in jobs[:3]] == [0, 16, 18]
    assert jobs[1][0].kwargs["second"] == jobs[2][0].kwargs["second"] == jobs[3][0].kwargs["second"] == 10
    assert jobs[3][0].kwargs["hour"] == "9-15" and jobs[3][0].kwargs["minute"] == "*"
    scheduler_module._scheduler = None

def test_mega_backup_job_is_registered(monkeypatch):
    captured = {}
    _fake_scheduler(monkeypatch, captured)
    monkeypatch.setattr(scheduler_module, "_scheduler", None)
    monkeypatch.setattr(scheduler_module, "MEGA_ENABLED", True)
    monkeypatch.setattr(scheduler_module, "MEGA_BACKUP_HOUR", 16)
    monkeypatch.setattr(scheduler_module, "MEGA_BACKUP_MINUTE", 5)
    monkeypatch.setattr(scheduler_module, "MEGA_BACKUP_WEEKDAYS", "mon-fri")
    backup = SimpleNamespace(run_backup=lambda reason: {"status": "uploaded", "reason": reason})
    scheduler_module.start_scheduler(backup)
    job = next(job for job in captured["jobs"] if job[2] == "mega_daily_backup")
    assert job[0].kwargs["day_of_week"] == "mon-fri"
    assert job[0].kwargs["hour"] == 16 and job[0].kwargs["minute"] == 5
    assert job[0].kwargs["timezone"] == scheduler_module.TIMEZONE
    assert job[3] is True
    scheduler_module._scheduler = None

def test_job_wrapper_records_readiness_result(monkeypatch):
    now = datetime(2026, 12, 17, 9, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    class FixedDateTime:
        @classmethod
        def now(cls, tz=None): return now
    monkeypatch.setattr(scheduler_module, "datetime", FixedDateTime)
    recorded = []
    monkeypatch.setattr(scheduler_module, "record_event", lambda *args: recorded.append(args))
    scheduler_module._job_wrapper("daily_readiness", lambda: {"ready": True})
    assert recorded[0][1] == "daily_readiness"

def test_isolation_job_runs_intraday_candle_backfill_after_stage(monkeypatch):
    calls = []
    monkeypatch.setattr(scheduler_module, "backfill_today_candles", lambda: calls.append("backfill") or {"status": "completed"})
    scheduler_module._job_wrapper("nifty_isolation", lambda: calls.append("isolation") or {"status": "isolated"})
    assert calls == ["isolation", "backfill"]

def test_stop_scheduler_shuts_down_running_scheduler(monkeypatch):
    calls = []
    fake = SimpleNamespace(running=True, shutdown=lambda wait: calls.append(wait))
    monkeypatch.setattr(scheduler_module, "_scheduler", fake)
    scheduler_module.stop_scheduler()
    assert calls == [False]
    assert scheduler_module._scheduler is None
