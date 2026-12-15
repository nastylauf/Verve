from urllib.parse import quote
from uuid import uuid4

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton as Button
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import func, select

from app.database.models import Subscription, User, UserLanguage
from app.services.subscriptions import grant, revoke

router = Router()
PRO_REQUEST = (
    "здравствуйте! хочу подключить полную версию Verve на 30 дней. подскажите, как оплатить?"
)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("paysupport"))
async def paysupport(message, settings):
    await message.answer(f"по вопросам оплаты напиши @{settings.support_username.lstrip('@')}")


@router.callback_query(F.data.startswith(("subscription:", "trial:", "lang:")))
async def purchase(callback, session, profile):
    parts = callback.data.split(":")
    if not profile or parts[-1] != str(callback.from_user.id):
        await callback.answer("эта кнопка недоступна", show_alert=True)
        return
    action = parts[0]
    owner = profile.telegram_id
    if action == "subscription":
        await callback.answer()
        await callback.message.answer(
            "для подключения полной версии напиши владелице",
            reply_markup=keyboard(
                [
                    [
                        Button(
                            text="подключить полную версию",
                            url=f"https://t.me/ryuwork?text={quote(PRO_REQUEST)}",
                        )
                    ],
                ]
            ),
        )
        from app.services.subscriptions import query

        eligible = await query(
            session,
            """SELECT 1 FROM users u JOIN subscriptions s ON s.user_id=u.id
            WHERE u.id=:uid AND trial_claimed_at IS NULL 
            AND (s.plan='FREE' OR s.expires_at<=now())""",
            uid=profile.id,
        )
        if eligible.first():
            await callback.message.answer(
                "попробуй полный тариф на 96 часов",
                reply_markup=keyboard(
                    [
                        [
                            Button(
                                text="🎁 попробовать 4 дня бесплатно",
                                callback_data=f"trial:{owner}",
                            )
                        ]
                    ]
                ),
            )
        return
    try:
        async with session.begin():
            if action == "trial":
                if not await grant(session, profile, "trial", f"trial:{profile.id}"):
                    raise ValueError("ты уже использовал пробный период")
            else:
                from app.services.subscriptions import locked_subscription

                sub = await locked_subscription(session, profile.id)
                now = await session.scalar(select(func.now()))
                if sub.plan == "PRO" and sub.expires_at and sub.expires_at > now:
                    raise ValueError("тариф уже изменился")
                languages = (
                    await session.scalars(
                        select(UserLanguage).where(
                            UserLanguage.user_id == profile.id, UserLanguage.active
                        )
                    )
                ).all()
                if len(parts) != 3 or parts[1] not in {lang.language for lang in languages}:
                    raise ValueError("язык недоступен")
                for lang in languages:
                    lang.active = lang.language == parts[1]
    except ValueError as error:
        await callback.answer(str(error), show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(
        "пробный период активирован на 96 часов. срок указан в /cabinet"
        if action == "trial"
        else "язык для базового тарифа сохранён"
    )


async def grant_card(message, profile, state, session):
    operation = uuid4().hex
    sub = await session.get(Subscription, profile.id)
    now = await session.scalar(select(func.now()))
    active = (
        sub
        and sub.plan == "PRO"
        and sub.status == "active"
        and sub.starts_at <= now
        and (sub.expires_at is None or sub.expires_at > now)
    )
    await session.commit()
    await state.update_data(
        grant_target=profile.id,
        grant_operation=operation,
        pro_start=sub.starts_at.isoformat() if active else None,
        pro_end=sub.expires_at.isoformat() if active and sub.expires_at else None,
    )
    await message.answer(
        f"имя: {profile.name}\nID: {profile.telegram_id}\n"
        f"тариф: {'полный' if active else 'базовый'}",
        reply_markup=keyboard(
            [
                [
                    Button(
                        text="подключить полный тариф на 30 дней",
                        callback_data=f"grant:{operation}:{message.from_user.id}",
                    )
                ]
            ]
            + (
                [
                    [
                        Button(
                            text="отключить полный тариф",
                            callback_data=f"revoke:{operation}:{message.from_user.id}",
                        )
                    ]
                ]
                if active
                else []
            )
        ),
    )


@router.callback_query(F.data.startswith(("grant:", "revoke:")))
async def manual(callback, session, state, settings):
    data = await state.get_data()
    operation = data.get("grant_operation")
    action = callback.data.split(":")[0]
    if (
        callback.from_user.id not in settings.admin_ids
        or not operation
        or callback.data != f"{action}:{operation}:{callback.from_user.id}"
        or (action == "revoke" and not data.get("pro_start"))
    ):
        await callback.answer("доступ закрыт", show_alert=True)
        return
    async with session.begin():
        target = await session.get(User, data["grant_target"])
        result = "пользователь не найден"
        if target and action == "revoke":
            changed = await revoke(
                session,
                target,
                data["pro_start"],
                data.get("pro_end"),
                operation,
                callback.from_user.id,
            )
            result = (
                "полный тариф отключён" if changed else "тариф изменился. открой карточку заново"
            )
        elif target:
            await grant(session, target, "manual", operation, callback.from_user.id)
            result = "готово"
    await state.clear()
    await callback.answer(result, show_alert=True)
