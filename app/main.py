import asyncio
import logging
import signal
from contextlib import ExitStack

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.base import DefaultKeyBuilder
from aiogram.fsm.storage.redis import RedisEventIsolation, RedisStorage
from redis.asyncio import Redis

from app.commands import public_commands
from app.config import Settings
from app.database.session import connect
from app.handlers import admin, clubs, study, subscriptions, user
from app.health import check
from app.middlewares import (
    PrivateChatMiddleware,
    RateLimitMiddleware,
    SessionMiddleware,
    UserMiddleware,
    safe_error,
)
from app.scheduler import JobRunner
from app.services import digests
from app.services.ai import AIService
from app.services.clubs import delivery

logger = logging.getLogger(__name__)


def create_dispatcher(settings, redis, sessions, bot_id):
    key_builder = DefaultKeyBuilder(with_bot_id=True)
    storage = RedisStorage(redis=redis, key_builder=key_builder)
    dispatcher = Dispatcher(
        storage=storage,
        events_isolation=RedisEventIsolation(
            redis=redis, key_builder=key_builder, lock_kwargs={"timeout": 210}
        ),
        settings=settings,
        ai=AIService(settings, redis, sessions),
    )
    dispatcher.errors.register(safe_error)
    dispatcher.include_routers(
        subscriptions.router, clubs.router, admin.router, study.router, user.router
    )
    for observer in (dispatcher.message, dispatcher.callback_query):
        observer.outer_middleware(PrivateChatMiddleware())
        observer.outer_middleware(RateLimitMiddleware(redis, bot_id))
        observer.outer_middleware(SessionMiddleware(sessions))
        observer.outer_middleware(UserMiddleware())
    return dispatcher


async def main():
    settings = Settings()
    if not settings.bot_token.get_secret_value():
        raise SystemExit("set BOT_TOKEN in .env")
    await check()
    bot = Bot(token=settings.bot_token.get_secret_value())
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    engine, sessions = connect(settings)
    from app.services.notifications import subscription_handler

    runner = JobRunner(sessions, subscription_handler(sessions, bot))
    runner.handlers["club"] = delivery(sessions, bot)
    runner.handlers["digest"] = digests.delivery(sessions, bot)
    runner.scheduler.add_job(
        digests.schedule, "interval", seconds=30, args=[sessions], max_instances=1
    )
    dispatcher = create_dispatcher(settings, redis, sessions, bot.id)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    try:
        with ExitStack() as signals:
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
                signals.callback(signal.signal, sig, previous)
            await bot.set_my_commands(public_commands(), request_timeout=12)
            if stop.is_set():
                return
            runner.start()
            logger.info("bot starting polling")
            polling_task = asyncio.create_task(
                dispatcher.start_polling(
                    bot,
                    close_bot_session=False,
                    handle_signals=False,
                    handle_as_tasks=False,
                    allowed_updates=["message", "callback_query"],
                )
            )
            stop_task = asyncio.create_task(stop.wait())
            try:
                await asyncio.wait((polling_task, stop_task), return_when=asyncio.FIRST_COMPLETED)
                if not polling_task.done():
                    await dispatcher.stop_polling()
                await polling_task
            finally:
                stop_task.cancel()
                await asyncio.gather(stop_task, return_exceptions=True)
    finally:
        if runner.scheduler.running:
            await runner.stop()
        await bot.session.close()
        await dispatcher.storage.close()
        await engine.dispose()
        logger.info("bot stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    # Library exceptions can include Telegram request URLs or responses.
    for name in ("aiogram", "apscheduler", "aiohttp"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
    try:
        asyncio.run(main())
    except Exception as error:
        logger.error("bot stopped (%s)", type(error).__name__)
        raise SystemExit(1) from None
