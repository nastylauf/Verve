import logging

from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, BotCommandScopeChat

from app.texts import COMMANDS

logger = logging.getLogger(__name__)


def public_commands():
    return [BotCommand(command=name, description=label) for name, label in COMMANDS.items()]


async def set_admin_commands(bot, chat_id):
    try:
        await bot.set_my_commands(
            [*public_commands(), BotCommand(command="admin", description="админ-панель")],
            scope=BotCommandScopeChat(chat_id=chat_id),
            request_timeout=5,
        )
    except TelegramAPIError as error:
        logger.warning("could not set admin command menu (%s)", type(error).__name__)
