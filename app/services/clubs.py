from datetime import timedelta
from decimal import Decimal
from math import ceil
from uuid import UUID

from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter
from aiohttp import ClientConnectorError
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.club_texts import TEMPLATES
from app.database.clubs import Booking, ClubSlot, Order, Payment, Waitlist
from app.database.models import NotificationJob, User

LANGUAGES = {
    "EN": "английский",
    "FR": "французский",
    "DE": "немецкий",
    "ES": "испанский",
    "ZH": "китайский",
}


async def waitlist(session, user_id, language):
    if language not in LANGUAGES:
        raise ValueError("неизвестный язык")
    await session.execute(
        insert(Waitlist).values(user_id=user_id, language=language).on_conflict_do_nothing()
    )


async def available(session, language):
    now = await session.scalar(select(func.now()))
    return (
        await session.scalars(
            select(ClubSlot)
            .where(
                ClubSlot.language == language,
                ClubSlot.status == "published",
                ClubSlot.starts_at > now,
                ClubSlot.starts_at <= now + timedelta(days=7),
            )
            .order_by(ClubSlot.starts_at)
        )
    ).all()


async def occupied(session, slot_id, now):
    return await session.scalar(
        select(func.count())
        .select_from(Booking)
        .where(
            Booking.slot_id == slot_id,
            or_(
                Booking.status == "paid",
                and_(Booking.status == "pending", Booking.reserved_until > now),
            ),
        )
    )


def promo_price(slot, code=None):
    if code:
        raise ValueError("промокод недоступен")
    return slot.price


async def reserve(session, slot_id, user_id):
    await session.get(User, user_id, with_for_update=True)
    slot = await session.get(ClubSlot, slot_id, with_for_update=True, populate_existing=True)
    now = await session.scalar(select(func.clock_timestamp()))
    if (
        not slot
        or slot.status != "published"
        or not now < slot.starts_at <= now + timedelta(days=7)
    ):
        raise ValueError("запись закрыта")
    await session.execute(
        update(Booking)
        .where(
            Booking.slot_id == slot_id, Booking.status == "pending", Booking.reserved_until <= now
        )
        .values(status="expired")
    )
    existing = await session.scalar(
        select(Booking).where(
            Booking.slot_id == slot_id,
            Booking.user_id == user_id,
            Booking.status.in_(["paid", "pending"]),
        )
    )
    if existing:
        if existing.status == "paid":
            raise ValueError("ты уже записан")
        return await session.get(Order, existing.id)
    if await session.scalar(
        select(Booking.id).where(
            Booking.user_id == user_id, Booking.status == "pending", Booking.reserved_until > now
        )
    ):
        raise ValueError("у тебя уже есть неоплаченная бронь")
    if slot.capacity and await occupied(session, slot_id, now) >= slot.capacity:
        raise ValueError("все места заняты")
    booking = Booking(
        slot_id=slot.id,
        user_id=user_id,
        status="pending",
        reserved_until=min(now + timedelta(minutes=15), slot.starts_at),
    )
    session.add(booking)
    await session.flush()
    order = Order(id=booking.id, amount=promo_price(slot))
    session.add(order)
    await session.flush()
    await enqueue(session, booking, "expire", booking.reserved_until)
    return order


async def enqueue(session, booking, event, when, version=None):
    key = f"club:{booking.id}:{event}:{(version or when).isoformat()}"
    await session.execute(
        insert(NotificationJob)
        .values(
            type="club",
            scheduled_at=when,
            dedupe_key=key,
            payload=dict(booking=str(booking.id), event=event, key=key),
        )
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
    )


async def reconcile(session, data):
    if data.get("status") != "succeeded" or data.get("paid") is not True:
        return
    try:
        oid = UUID(data["metadata"]["order_id"])
    except (ValueError, TypeError, KeyError):
        return
    booking = await session.get(Booking, oid)
    if not booking:
        return
    slot = await session.get(
        ClubSlot, booking.slot_id, with_for_update=True, populate_existing=True
    )
    await session.refresh(booking)
    order = await session.get(Order, oid, with_for_update=True, populate_existing=True)
    pid = data["id"]
    if (
        order.provider_id not in (None, pid)
        or data["amount"]["currency"] != order.currency
        or Decimal(data["amount"]["value"]) * 100 != order.amount
    ):
        return
    order.provider_id = pid
    payment = await session.get(Payment, pid)
    refunded = Decimal(data.get("refunded_amount", {}).get("value", "0")) * 100
    if payment and not refunded:
        return
    if not payment:
        payment = Payment(order_id=oid, provider_id=pid, status="received", details={})
        session.add(payment)
    if refunded:
        if refunded == order.amount:
            payment.status = booking.status = "refunded"
        else:
            payment.status = "review"
            payment.details = {"reason": "partial refund"}
        return
    now = await session.scalar(select(func.clock_timestamp()))
    repeat = await session.scalar(
        select(Booking.id).where(
            Booking.slot_id == slot.id,
            Booking.user_id == booking.user_id,
            Booking.id != oid,
            Booking.status == "paid",
        )
    )
    valid = booking.status == "pending" and booking.reserved_until > now
    if (
        repeat
        or slot.status != "published"
        or slot.starts_at <= now
        or (not valid and slot.capacity and await occupied(session, slot.id, now) >= slot.capacity)
    ):
        booking.status = "expired"
        payment.status = "review"
        payment.details = {"reason": "seat unavailable after payment"}
        return
    booking.status = payment.status = "paid"
    await enqueue(session, booking, "workbook", now)
    await enqueue(session, booking, "reminder", max(now, slot.starts_at - timedelta(minutes=15)))


async def change_slot(session, slot_id, new_time=None):
    slot = await session.get(ClubSlot, slot_id, with_for_update=True)
    now = await session.scalar(select(func.clock_timestamp()))
    if (
        not slot
        or slot.status != "published"
        or slot.starts_at <= now
        or (new_time and (new_time <= now or new_time == slot.starts_at))
    ):
        raise ValueError("проверь слот и дату")
    if new_time:
        slot.starts_at = new_time
    else:
        slot.status = "cancelled"
    bookings = (
        await session.scalars(
            select(Booking).where(
                Booking.slot_id == slot_id, Booking.status.in_(["paid", "pending"])
            )
        )
    ).all()
    for b in bookings:
        if b.status == "pending":
            b.status = "expired"
            continue
        await session.execute(
            update(NotificationJob)
            .where(
                NotificationJob.type == "club",
                NotificationJob.status == "pending",
                NotificationJob.payload["booking"].astext == str(b.id),
                NotificationJob.payload["event"].astext.in_(["reminder", "moved"]),
            )
            .values(status="done")
        )
        if new_time:
            await enqueue(session, b, "reminder", max(now, new_time - timedelta(minutes=15)), now)
            await enqueue(session, b, "moved", now)
        else:
            payment = await session.scalar(select(Payment).where(Payment.order_id == b.id))
            if payment:
                payment.status = "review"
                payment.details = {"reason": "club cancelled"}
            await enqueue(session, b, "cancelled", now)


def delivery(sessions, bot):
    async def deliver(payload):
        async with sessions.begin() as session:
            b = await session.get(Booking, UUID(payload["booking"]))
            if not b:
                return
            slot = await session.get(ClubSlot, b.slot_id, with_for_update=True)
            await session.refresh(b)
            now = await session.scalar(select(func.clock_timestamp()))
            event = payload["event"]
            if event == "expire":
                if b.status == "pending" and b.reserved_until <= now:
                    b.status = "expired"
                return
            if b.status != "paid" or (event != "cancelled" and slot.status != "published"):
                return
            if event == "reminder" and not now < slot.starts_at <= now + timedelta(minutes=15):
                return
            chat = (await session.get(User, b.user_id)).telegram_id
            job = await session.scalar(
                select(NotificationJob)
                .where(NotificationJob.dedupe_key == payload["key"])
                .with_for_update()
            )
            if not job or job.status == "done" or job.payload.get("delivery"):
                return
            job.payload = {**job.payload, "delivery": "uncertain"}
        try:
            await send_club_message(bot, chat, event, slot, now)
        except (TelegramRetryAfter, TelegramNetworkError) as error:
            if isinstance(error, TelegramNetworkError) and not isinstance(
                error.__context__, ClientConnectorError
            ):
                raise
            async with sessions.begin() as session:
                current = await session.get(NotificationJob, job.id)
                current.payload = payload
            raise
        async with sessions.begin() as session:
            current = await session.get(NotificationJob, job.id)
            current.payload = {**payload, "delivery": "sent"}

    return deliver


async def send_club_message(bot, chat, event, slot, now):
    if event == "workbook":
        if slot.workbook_kind == "document":
            await bot.send_document(chat, slot.workbook)
        else:
            await bot.send_message(chat, slot.workbook)
    elif event == "reminder":
        minutes = ceil((slot.starts_at - now).total_seconds() / 60)
        await bot.send_message(
            chat,
            TEMPLATES[slot.language].format(minutes=minutes, url=slot.meeting_url),
        )
    elif event == "moved":
        await bot.send_message(chat, f"новое время клуба: {slot.starts_at:%d.%m %H:%M} UTC")
    elif event == "cancelled":
        await bot.send_message(chat, "встреча отменена. по вопросу возврата напиши @ryuwork")
