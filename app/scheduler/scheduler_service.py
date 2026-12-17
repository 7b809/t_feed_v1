# app/scheduler/scheduler_service.py
#
# Schedules:
#   * Job 1 (Upstox instrument master) : Mon-Fri at SCHEDULE_HOUR:SCHEDULE_MINUTE IST
#   * Pivot Levels       : Mon-Fri at LEVELS_COMPUTE_HOUR:LEVELS_COMPUTE_MINUTE IST

from __future__ import annotations

import asyncio
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import Settings
from app.services.upstox_instrument_master_service import UpstoxInstrumentMasterService, RefreshConflict, InstrumentMasterRefreshError

logger = logging.getLogger(__name__)


class SchedulerService:
    def __init__(
        self,
        config: Settings,
        job_service: UpstoxInstrumentMasterService,
        levels_service=None,
        option_chain_service=None,
        mega_backup_service=None,
    ):
        self.config = config
        self.job_service = job_service
        self.levels_service = levels_service
        self.option_chain_service = option_chain_service
        self.mega_backup_service = mega_backup_service
        self.scheduler: BackgroundScheduler | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------------ #
    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if not self.config.scheduler_enabled or self.scheduler is not None:
            return
        days = self.config.schedule_weekdays
        self.scheduler = BackgroundScheduler(timezone=self.config.schedule_timezone)

        # Job 1 — Upstox instrument-master refresh
        self.scheduler.add_job(
            self._run,
            trigger=CronTrigger(
                day_of_week=days,
                hour=self.config.schedule_hour,
                minute=self.config.schedule_minute,
                timezone=self.config.schedule_timezone,
            ),
            id="upstox-instrument-master-weekday-refresh",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )

        if self.option_chain_service is not None and self.config.option_chain_enabled:
            self.scheduler.add_job(
                self._run_option_chain_daily,
                trigger=CronTrigger(day_of_week=days,
                                    hour=self.config.option_chain_selection_hour,
                                    minute=self.config.option_chain_selection_minute,
                                    second=self.config.option_chain_selection_second,
                                    timezone=self.config.market_timezone),
                id="nifty-option-chain-daily-selection",
                replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=120,
            )
            self.scheduler.add_job(
                self._refresh_option_chain,
                trigger=IntervalTrigger(seconds=self.config.option_chain_poll_seconds,
                                        timezone=self.config.market_timezone),
                id="nifty-option-chain-intraday-refresh",
                replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=30,
            )

        # Daily MEGA data backup (weekday, default 16:05 Asia/Kolkata).
        if self.mega_backup_service is not None and self.config.mega_backup_enabled:
            self.scheduler.add_job(
                self._run_mega_backup,
                trigger=CronTrigger(
                    day_of_week=self.config.mega_backup_weekdays,
                    hour=self.config.mega_backup_hour,
                    minute=self.config.mega_backup_minute,
                    timezone=self.config.schedule_timezone,
                ),
                id="ema-project-daily-mega-backup",
                name="EMA Project Daily MEGA Backup",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=3600,
            )

        # Pivot Levels at LEVELS_COMPUTE_HOUR:LEVELS_COMPUTE_MINUTE
        if self.levels_service is not None and self.config.levels_enabled:
            self.scheduler.add_job(
                self._compute_levels,
                trigger=CronTrigger(
                    day_of_week=days,
                    hour=self.config.levels_compute_hour,
                    minute=self.config.levels_compute_minute,
                    second=0,
                    timezone=self.config.schedule_timezone,
                ),
                id="levels-daily-compute",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=3600,
            )

        self.scheduler.start()
        if self.mega_backup_service is not None and self.config.mega_backup_enabled:
            logger.info(
                "MEGA backup scheduled weekdays=%s time=%02d:%02d timezone=%s "
                "destination=%s retention=%d",
                self.config.mega_backup_weekdays,
                self.config.mega_backup_hour,
                self.config.mega_backup_minute,
                self.config.schedule_timezone,
                self.config.mega_backup_folder,
                self.config.mega_backup_retention,
            )
        logger.info(
            "Scheduler started weekdays=%s instrument_master_time=%02d:%02d "
            "levels_time=%02d:%02d timezone=%s",
            days,
            self.config.schedule_hour,
            self.config.schedule_minute,
            self.config.levels_compute_hour,
            self.config.levels_compute_minute,
            self.config.schedule_timezone,
        )

    # ------------------------------------------------------------------ #
    def _run(self) -> None:
        try:
            self.job_service.refresh("scheduled")
        except RefreshConflict:
            logger.warning("Scheduled instrument-master refresh skipped because another refresh is running")
        except InstrumentMasterRefreshError:
            logger.exception("Scheduled Upstox instrument-master refresh failed; using last known-good catalog")
        except Exception:
            logger.exception("Scheduled instrument-master refresh failed; using last known-good catalog")

    def _run_option_chain_daily(self) -> None:
        if self.option_chain_service is None:
            return
        try:
            result = self.option_chain_service.run_daily()
            logger.info("Scheduled NIFTY option-chain selection result=%s", result)
        except Exception:
            logger.exception("Scheduled NIFTY option-chain job failed")

    def _refresh_option_chain(self) -> None:
        if self.option_chain_service is None:
            return
        try:
            result = self.option_chain_service.refresh_intraday()
            if result.get("status") not in {"not_active", "outside_market_hours"}:
                logger.debug("NIFTY option-chain intraday refresh result=%s", result)
        except Exception:
            logger.exception("NIFTY option-chain intraday refresh failed")

    def _run_mega_backup(self) -> None:
        if self.mega_backup_service is None:
            return
        try:
            result = self.mega_backup_service.run_backup(reason="scheduled")
            logger.info("Scheduled MEGA backup completed status=%s", result.get("status"))
        except Exception:
            logger.exception("Scheduled MEGA backup failed unexpectedly")

    def _compute_levels(self) -> None:
        if self.levels_service is None or self._loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(
                self.levels_service.compute_all(trigger="scheduled"),
                self._loop,
            )
            logger.info(
                "Scheduled levels compute triggered at %02d:%02d",
                self.config.levels_compute_hour,
                self.config.levels_compute_minute,
            )
        except Exception:
            logger.exception("Failed to trigger scheduled levels compute")

    # ------------------------------------------------------------------ #
    def shutdown(self) -> None:
        if self.scheduler is not None:
            self.scheduler.shutdown(wait=True)
            self.scheduler = None