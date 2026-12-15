from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramRetryAfter
from sqlalchemy import func, select

from app.database.models import User, UserLanguage
from app.handlers.subscriptions import Button, keyboard
from app.services.subscriptions import locked_subscription, query

EXPIRED = (
    "твой полный тариф на месяц закончился! 💔\n\n"
    "если хочешь продлить подписку и продолжить заниматься в полном формате — напиши @ryuwork"
)


def subscription_handler(sessions, bot):
    async def deliver(payload):
        async with sessions.begin() as session:
            user = await session.get(User, payload["user_id"])
            if not user:
                return
            sub = await locked_subscription(session, user.id)
            end = datetime.fromisoformat(payload["end"])
            revoked = payload["event"] == "revoked"
            if revoked and (sub.plan != "FREE" or sub.starts_at != end):
                return
            if not revoked and sub.expires_at != end:
                return
            now = await session.scalar(select(func.now()))
            markup = None
            if revoked or payload["event"] == "expiry":
                if now < end:
                    return
                msg = "твой пробный период закончился" if sub.source == "trial" else EXPIRED
                if revoked:
                    msg = "администратор отключил полный тариф. теперь у тебя базовый тариф"
                sub.plan = "FREE"
                langs = (
                    await session.scalars(
                        select(UserLanguage.language).where(
                            UserLanguage.user_id == user.id, UserLanguage.active
                        )
                    )
                ).all()
                if len(langs) > 1:
                    msg += "\n\nвыбери один язык для базового тарифа"
                    markup = keyboard(
                        [
                            [Button(text=lang, callback_data=f"lang:{lang}:{user.telegram_id}")]
                            for lang in langs
                        ]
                    )
            else:
                if now >= end:
                    return
                date = end.astimezone(ZoneInfo(user.timezone)).strftime("%d.%m.%Y")
                msg = f"полный тариф активен до {date}"
            # A process lost between commit and Telegram's receipt leaves a visible
            # uncertain result. An expired lease must not repeat that delivery.
            reserved = await query(
                session,
                """UPDATE notification_jobs SET
                payload=payload || '{"delivery":"uncertain"}'::jsonb
                WHERE dedupe_key=:key AND NOT (payload ? 'delivery') RETURNING id""",
                key=payload["delivery_key"],
            )
            if not reserved.first():
                return
        try:
            await bot.send_message(user.telegram_id, msg, reply_markup=markup)
        except TelegramRetryAfter:
            async with sessions.begin() as session:
                await query(
                    session,
                    "UPDATE notification_jobs SET payload=payload-'delivery' WHERE dedupe_key=:key",
                    key=payload["delivery_key"],
                )
            raise
        async with sessions.begin() as session:
            await query(
                session,
                """UPDATE notification_jobs SET
                payload=payload || '{"delivery":"sent"}'::jsonb WHERE dedupe_key=:key""",
                key=payload["delivery_key"],
            )

    return deliver
