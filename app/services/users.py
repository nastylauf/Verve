from datetime import UTC, datetime

from app.database.models import Subscription
from app.database.repositories.users import ensure_defaults, upsert_user


async def register(session, telegram_user, timezone):
    async with session.begin():
        profile = await upsert_user(session, telegram_user, timezone)
        await ensure_defaults(session, profile.id)
    return profile


async def current_subscription(session, profile):
    subscription = await session.get(Subscription, profile.id)
    now = datetime.now(UTC)
    if (
        subscription
        and subscription.plan == "PRO"
        and subscription.status == "active"
        and subscription.starts_at <= now
        and (subscription.expires_at is None or subscription.expires_at > now)
    ):
        return "PRO", subscription.expires_at
    return "FREE", None
