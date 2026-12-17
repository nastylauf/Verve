import logging

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message

from app.database.repositories.users import find_user

logger = logging.getLogger(__name__)


class PrivateChatMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        message = event.message if isinstance(event, CallbackQuery) else event
        if not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE:
            if isinstance(event, CallbackQuery):
                await event.answer("эта кнопка доступна только в личном чате", show_alert=True)
            return None
        return await handler(event, data)


class RateLimitMiddleware(BaseMiddleware):
    def __init__(self, redis, bot_id):
        self.redis = redis
        self.bot_id = bot_id

    async def __call__(self, handler, event, data):
        # Cap bursts across bot processes.
        kind = "callback" if isinstance(event, CallbackQuery) else "message"
        settings = data["settings"]
        key = f"verve:{self.bot_id}:rate:{event.from_user.id}:{kind}"
        allowed = await self.redis.eval(
            """
            local count = redis.call('INCR', KEYS[1])
            if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
            return count <= tonumber(ARGV[2])
            """,
            1,
            key,
            getattr(settings, kind + "_window"),
            getattr(settings, kind + "_limit"),
        )
        if not allowed:
            if isinstance(event, CallbackQuery):
                await event.answer("подожди пару секунд")
            return None
        return await handler(event, data)


class SessionMiddleware(BaseMiddleware):
    def __init__(self, sessions):
        self.sessions = sessions

    async def __call__(self, handler, event, data):
        async with self.sessions() as session:
            data["session"] = session
            return await handler(event, data)


class UserMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        profile = await find_user(data["session"], event.from_user.id)
        # Finish the read transaction before handlers can perform network I/O.
        await data["session"].commit()
        data["profile"] = profile
        return await handler(event, data)


async def safe_error(event):
    logger.error("update failed (%s)", type(event.exception).__name__)
    callback = event.update.callback_query
    try:
        if callback:
            await callback.answer("что-то пошло не так. попробуй ещё раз", show_alert=True)
        elif event.update.message and event.update.message.chat.type == ChatType.PRIVATE:
            await event.update.message.answer("что-то пошло не так. попробуй ещё раз")
    except Exception as error:
        logger.warning("failed to report update error (%s)", type(error).__name__)
    return True
