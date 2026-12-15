from sqlalchemy import select

from app.database.models import UserLanguage
from app.services.users import current_subscription


async def active_languages(session, user):
    """Effective languages for study. Preserve selections until the user chooses one."""
    tariff, _ = await current_subscription(session, user)
    limit = 2 if tariff == "PRO" else 1
    selected = (
        await session.scalars(
            select(UserLanguage.language)
            .where(UserLanguage.user_id == user.id, UserLanguage.active)
            .order_by(UserLanguage.id)
        )
    ).all()
    return tuple(selected) if len(selected) <= limit else ()
