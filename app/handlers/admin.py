from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup

from app.database.repositories.users import count_users, find_user
from app.keyboards import admin_menu

router = Router()


class AdminSearch(StatesGroup):
    telegram_id = State()


@router.message(Command("admin"))
async def admin(message, settings, state):
    if message.from_user.id not in settings.admin_ids:
        await message.answer("доступ закрыт")
        return
    await state.clear()
    await message.answer("админ-панель", reply_markup=admin_menu(message.from_user.id))


@router.callback_query(F.data.startswith("admin:"))
async def admin_action(callback, settings, session, state):
    owner = callback.from_user.id
    if owner not in settings.admin_ids or callback.data not in {
        f"admin:count:{owner}",
        f"admin:find:{owner}",
    }:
        await callback.answer("доступ закрыт", show_alert=True)
        return
    await callback.answer()
    if callback.data == f"admin:count:{owner}":
        await state.clear()
        total = await count_users(session)
        await session.commit()
        await callback.message.answer(f"пользователей: {total}")
    else:
        await state.clear()
        await state.set_state(AdminSearch.telegram_id)
        await callback.message.answer(
            "пришли Telegram ID или @username пользователя или отправь /cancel"
        )


@router.message(AdminSearch.telegram_id, ~F.text.startswith("/"))
async def admin_search(message, settings, session, state):
    if message.from_user.id not in settings.admin_ids:
        await state.clear()
        await message.answer("доступ закрыт")
        return
    value = (message.text or "").strip()
    if value.startswith("@"):
        from sqlalchemy import func, select

        from app.database.models import User

        matches = (
            await session.scalars(
                select(User).where(func.lower(User.username) == value[1:].lower()).limit(2)
            )
        ).all()
        profile = matches[0] if len(matches) == 1 else None
    elif value.isascii() and value.isdecimal() and len(value) <= 19 and 0 < int(value) < 2**63:
        profile = await find_user(session, int(value))
    else:
        await message.answer("пришли Telegram ID или @username")
        return
    await session.commit()
    await state.clear()
    if profile is None:
        await message.answer("пользователь с таким ID не найден")
        return
    from app.handlers.subscriptions import grant_card

    await grant_card(message, profile, state, session)
