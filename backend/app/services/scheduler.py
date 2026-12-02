"""APScheduler-backed cron and interval job manager for scheduled notebook runs."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Bot

logger = logging.getLogger(__name__)


class BotSchedulerService:
    """Manages APScheduler cron and interval jobs for bot notebook executions."""

    def __init__(self, trigger_callback: Callable[[str], Awaitable[None]]) -> None:
        self._scheduler = AsyncIOScheduler(timezone=timezone.utc)
        self._trigger_callback = trigger_callback
        self._started = False

    def start(self) -> None:
        if not self._started:
            self._scheduler.start()
            self._started = True

    def shutdown(self) -> None:
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False

    def _job_id(self, bot_id: str) -> str:
        return f"bot_schedule:{bot_id}"

    def sync_bot_job(self, bot: Bot) -> datetime | None:
        """Register, update, or remove a bot's scheduled job and return next run time."""
        job_id = self._job_id(bot.id)
        existing = self._scheduler.get_job(job_id)
        if existing is not None:
            self._scheduler.remove_job(job_id)

        if not bot.schedule_enabled:
            return None

        trigger = None
        if bot.schedule_cron:
            trigger = CronTrigger.from_crontab(bot.schedule_cron.strip(), timezone=timezone.utc)
        elif bot.schedule_interval_seconds and bot.schedule_interval_seconds >= 5:
            trigger = IntervalTrigger(seconds=bot.schedule_interval_seconds, timezone=timezone.utc)
        else:
            return None

        job = self._scheduler.add_job(
            self._trigger_callback,
            trigger=trigger,
            args=[bot.id],
            id=job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        return job.next_run_time

    def remove_bot_job(self, bot_id: str) -> None:
        job_id = self._job_id(bot_id)
        if self._scheduler.get_job(job_id) is not None:
            self._scheduler.remove_job(job_id)

    async def load_from_db(self, session: AsyncSession) -> int:
        """Load all enabled bot schedules on server startup."""
        res = await session.execute(select(Bot).where(Bot.schedule_enabled.is_(True)))
        count = 0
        for bot in res.scalars().all():
            try:
                bot.next_run_at = self.sync_bot_job(bot)
                count += 1
            except Exception as exc:
                logger.warning("Failed to restore schedule for bot %s: %s", bot.id, exc)
        await session.commit()
        return count
