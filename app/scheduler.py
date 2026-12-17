import asyncio
import logging
from datetime import timedelta
from uuid import uuid4

from aiogram.exceptions import TelegramRetryAfter
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import and_, func, or_, select, update

from app.database.models import NotificationJob

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
LEASE = timedelta(seconds=60)


async def claim(sessions):
    async with sessions.begin() as session:
        now = await session.scalar(select(func.clock_timestamp()))
        eligible = or_(
            and_(NotificationJob.status == "pending", NotificationJob.scheduled_at <= now),
            and_(NotificationJob.status == "running", NotificationJob.lease_until <= now),
        )
        statement = (
            select(NotificationJob)
            .where(eligible)
            .order_by(
                NotificationJob.type == "digest", NotificationJob.scheduled_at, NotificationJob.id
            )
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        job = (await session.scalars(statement)).first()
        if job is None:
            return None
        if job.attempts >= MAX_ATTEMPTS:
            job.status = "failed"
            job.lease_until = None
            job.lease_token = None
            return None
        job.status = "running"
        job.lease_token = uuid4()
        job.lease_until = now + LEASE
        job.attempts += 1
        return job


async def run_one(sessions, handlers):
    job = await claim(sessions)
    if job is None:
        return
    status = "done"
    retry_delay = None
    try:
        async with asyncio.timeout(30):
            await handlers[job.type](job.payload)
    except Exception as error:
        logger.warning("job %s attempt %s failed (%s)", job.id, job.attempts, type(error).__name__)
        status = "failed"
        if job.attempts < MAX_ATTEMPTS:
            status = "pending"
            seconds = (
                error.retry_after if isinstance(error, TelegramRetryAfter) else 2**job.attempts
            )
            retry_delay = timedelta(seconds=seconds)
    values = {"status": status, "lease_until": None, "lease_token": None}
    if retry_delay is not None:
        values["scheduled_at"] = func.clock_timestamp() + retry_delay
    async with sessions.begin() as session:
        await session.execute(
            update(NotificationJob)
            .where(
                NotificationJob.id == job.id,
                NotificationJob.status == "running",
                NotificationJob.lease_token == job.lease_token,
            )
            .values(**values)
        )


async def smoke_job(payload):
    logger.info("scheduler smoke job completed")


class JobRunner:
    def __init__(self, sessions, subscription_handler=None):
        self.handlers = {"smoke": smoke_job}
        if subscription_handler:
            self.handlers["subscription"] = subscription_handler
        self.sessions = sessions
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self.active = None
        self.stopping = False

    def start(self):
        self.scheduler.add_job(self.tick, "interval", seconds=2, max_instances=1, coalesce=True)
        self.scheduler.start()

    async def tick(self):
        if self.stopping:
            return
        self.active = asyncio.current_task()
        try:
            await run_one(self.sessions, self.handlers)
        except Exception as error:
            logger.error("scheduler tick failed (%s)", type(error).__name__)
        finally:
            self.active = None

    async def stop(self):
        self.stopping = True
        self.scheduler.pause()
        if self.active is not None:
            await self.active
        self.scheduler.shutdown()
        await asyncio.sleep(0)
