from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text

from app.database.models import AdminLog, NotificationJob, Subscription


async def query(session, sql, **params):
    return await session.execute(text(sql), params)


async def locked_subscription(session, uid):
    return await session.get(Subscription, uid, with_for_update=True, populate_existing=True)


async def grant(session, user, source, operation, actor=None):
    sub = await locked_subscription(session, user.id)
    now = await session.scalar(select(func.clock_timestamp()))
    old = await query(
        session, "SELECT 1 FROM subscription_history WHERE operation_id=:op", op=operation
    )
    if old.first():
        return False
    if source == "trial":
        claimed = await query(
            session,
            """UPDATE users SET trial_claimed_at=:now WHERE id=:uid
            AND trial_claimed_at IS NULL RETURNING id""",
            now=now,
            uid=user.id,
        )
        if not claimed.first() or (sub.plan == "PRO" and sub.expires_at and sub.expires_at > now):
            raise ValueError("триал недоступен")
    start = max(now, sub.expires_at) if sub.plan == "PRO" and sub.expires_at else now
    end = start + timedelta(days=4 if source == "trial" else 30)
    await query(
        session,
        """INSERT INTO subscription_history
        (operation_id,user_id,source,granted_at,starts_at,expires_at)
        VALUES (:op,:uid,:source,:now,:start,:end)""",
        op=operation,
        uid=user.id,
        source=source,
        now=now,
        start=start,
        end=end,
    )
    sub.plan, sub.status, sub.source = "PRO", "active", source
    sub.starts_at, sub.expires_at = min(now, start), end
    if actor is not None:
        session.add(
            AdminLog(
                actor=actor,
                target=user.telegram_id,
                action="grant_pro",
                details=dict(
                    operation_id=operation,
                    source=source,
                    starts_at=start.isoformat(),
                    expires_at=end.isoformat(),
                ),
            )
        )
    await schedule(session, user, end, source, operation)
    return True


async def cancel_pending(session, user):
    await query(
        session,
        """UPDATE notification_jobs SET status='done' WHERE type='subscription'
        AND status='pending' AND payload->>'user_id'=:uid""",
        uid=str(user.id),
    )


async def revoke(session, user, expected_start, expected_end, operation, actor):
    sub = await locked_subscription(session, user.id)
    now = await session.scalar(select(func.clock_timestamp()))
    if (
        sub.plan != "PRO"
        or sub.status != "active"
        or sub.starts_at.isoformat() != expected_start
        or (sub.expires_at.isoformat() if sub.expires_at else None) != expected_end
        or (sub.expires_at and sub.expires_at <= now)
    ):
        return False
    session.add(
        AdminLog(
            actor=actor,
            target=user.telegram_id,
            action="revoke_pro",
            details=dict(
                operation_id=operation, previous_source=sub.source, previous_end=expected_end
            ),
        )
    )
    sub.plan, sub.source, sub.starts_at, sub.expires_at = "FREE", "manual", now, None
    await cancel_pending(session, user)
    key = f"{operation}:revoked"
    session.add(
        NotificationJob(
            type="subscription",
            scheduled_at=now,
            dedupe_key=key,
            payload=dict(user_id=user.id, event="revoked", end=now.isoformat(), delivery_key=key),
        )
    )
    return True


async def schedule(session, user, end, source, operation):
    await cancel_pending(session, user)
    events = {"expiry": end}
    if source != "trial":
        events["reminder"] = end - timedelta(days=3)
    if source == "manual":
        events["activation"] = await session.scalar(select(func.now()))
    for event, when in events.items():
        session.add(
            NotificationJob(
                type="subscription",
                dedupe_key=f"{operation}:{event}",
                scheduled_at=when,
                payload=dict(
                    event=event,
                    user_id=user.id,
                    end=end.isoformat(),
                    delivery_key=f"{operation}:{event}",
                ),
            )
        )


async def consume(session, user, feature, language=None):
    if feature not in {"card_tts", "translation", "detector", "audio", "error_practice", "dialog"}:
        return False
    sub = await locked_subscription(session, user.id)
    if language is not None:
        from app.services.access import active_languages

        if language not in await active_languages(session, user):
            return False
    now = await session.scalar(select(func.clock_timestamp()))
    if sub.plan == "PRO" and sub.status == "active" and sub.expires_at and sub.expires_at > now:
        return True
    if feature == "card_tts":
        return True
    limits = {"translation": 30, "detector": 15}
    if feature not in limits:
        return False
    month = now.astimezone(ZoneInfo(user.timezone)).date().replace(day=1)
    result = await query(
        session,
        """INSERT INTO usage_counters VALUES (:uid,:feature,:period,1)
        ON CONFLICT(user_id,feature,period) DO UPDATE SET used=usage_counters.used+1
        WHERE usage_counters.used<:limit RETURNING used""",
        uid=user.id,
        feature=feature,
        period=month,
        limit=limits[feature],
    )
    return bool(result.first())
