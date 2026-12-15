from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.database.models import Subscription, User, UserSettings


async def upsert_user(session, telegram_user, timezone):
    statement = insert(User).values(
        telegram_id=telegram_user.id,
        name=telegram_user.full_name,
        username=telegram_user.username,
        timezone=timezone,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[User.telegram_id],
        set_={
            "name": statement.excluded.name,
            "username": statement.excluded.username,
            "last_active_at": func.clock_timestamp(),
        },
    ).returning(User)
    return (await session.scalars(statement)).one()


async def ensure_defaults(session, user_id):
    await session.execute(
        insert(Subscription)
        .values(user_id=user_id, plan="FREE", source="registration", status="active")
        .on_conflict_do_nothing(index_elements=[Subscription.user_id])
    )
    await session.execute(
        insert(UserSettings)
        .values(user_id=user_id)
        .on_conflict_do_nothing(index_elements=[UserSettings.user_id])
    )


async def find_user(session, telegram_id):
    return await session.scalar(select(User).where(User.telegram_id == telegram_id))


async def count_users(session):
    return await session.scalar(select(func.count()).select_from(User))
