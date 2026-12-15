from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command, CommandStart

from app.commands import set_admin_commands
from app.keyboards import cabinet_menu, main_menu
from app.services.users import current_subscription, register
from app.texts import CABINET, MATERIALS, STUDY

router = Router()


@router.message(CommandStart())
async def start(message, session, settings):
    await register(session, message.from_user, settings.default_timezone)
    await message.answer("привет! выбирай, чем займёмся в Verve", reply_markup=main_menu())
    if message.from_user.id in settings.admin_ids:
        await set_admin_commands(message.bot, message.chat.id)


@router.message(F.text == MATERIALS)
async def materials(message):
    await message.answer("бесплатные материалы скоро появятся здесь")


@router.message(Command("study"))
@router.message(F.text == STUDY)
async def study(message):
    await message.answer("раздел занятий языками ещё готовится")


@router.message(Command("settings"))
async def settings_menu(message):
    await message.answer("настройки языков и рассылки появятся позже")


@router.message(Command("support"))
async def support(message, settings):
    await message.answer(f"напиши нам: @{settings.support_username.lstrip('@')}")


@router.message(Command("cancel"))
async def cancel(message, state):
    active = await state.get_state()
    await state.clear()
    await message.answer(
        "действие отменено" if active else "сейчас нет активного действия",
        reply_markup=main_menu(),
    )


@router.message(Command("cabinet"))
@router.message(F.text == CABINET)
async def cabinet(message, session, profile, settings):
    if profile is None:
        await message.answer("отправь /start, чтобы создать профиль")
        return
    tariff, expires_at = await current_subscription(session, profile)
    await session.commit()
    timezone = ZoneInfo(profile.timezone)
    registered = profile.created_at.astimezone(timezone).strftime("%d.%m.%Y")
    username = f" (@{profile.username})" if profile.username else ""
    pro = tariff == "PRO"
    tariff = "полный" if pro else "базовый"
    if expires_at:
        tariff += f" · до {expires_at.astimezone(timezone):%d.%m.%Y}"
    await message.answer(
        f"имя: {profile.name}{username}\n"
        f"ID: {profile.telegram_id}\n"
        f"дата регистрации: {registered}\n"
        f"тариф: {tariff}",
        reply_markup=cabinet_menu(profile.telegram_id, settings.support_url, pro),
    )


@router.callback_query()
async def unknown_callback(callback):
    await callback.answer("эта кнопка недоступна", show_alert=True)
