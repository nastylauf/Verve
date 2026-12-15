from decimal import Decimal
from urllib.parse import urlsplit
from uuid import UUID

from aiohttp import BasicAuth, ClientSession, ClientTimeout
from sqlalchemy import func, select

from app.database.clubs import Booking, Order
from app.services.clubs import reconcile, reserve


def configured(settings):
    return bool(
        settings.yookassa_shop_id
        and settings.yookassa_secret_key
        and settings.base_url
        and settings.base_url.startswith("https://")
        and urlsplit(settings.base_url).hostname
    )


async def request(settings, payment_id=None, *, order=None):
    url = "https://api.yookassa.ru/v3/payments"
    auth = BasicAuth(settings.yookassa_shop_id, settings.yookassa_secret_key.get_secret_value())
    async with ClientSession(auth=auth, timeout=ClientTimeout(total=10)) as client:
        if order:
            body = {
                "amount": {"value": f"{Decimal(order.amount) / 100:.2f}", "currency": "RUB"},
                "capture": True,
                "description": "Verve Speaking Club",
                "metadata": {"order_id": str(order.id)},
                "confirmation": {
                    "type": "redirect",
                    "return_url": settings.base_url.rstrip("/") + "/clubs/return",
                },
            }
            response = await client.post(
                url, json=body, headers={"Idempotence-Key": str(order.id)}, allow_redirects=False
            )
        else:
            response = await client.get(f"{url}/{UUID(payment_id)}", allow_redirects=False)
        async with response:
            response.raise_for_status()
            return await response.json()


async def checkout(session, settings, slot_id, user_id):
    if not configured(settings):
        raise ValueError("оплата пока недоступна. напиши в /support")
    async with session.begin():
        order = await reserve(session, slot_id, user_id)
        booking = await session.get(Booking, order.id)
        if order.payment_url:
            return order.payment_url, booking.reserved_until
    data = await request(settings, order=order)
    url = data.get("confirmation", {}).get("confirmation_url", "")
    if (
        data.get("metadata", {}).get("order_id") != str(order.id)
        or data["amount"]["currency"] != "RUB"
        or Decimal(data["amount"]["value"]) * 100 != order.amount
        or not url.startswith("https://")
    ):
        raise ValueError("проверь статус оплаты через /support")
    async with session.begin():
        booking = await session.get(Booking, order.id, with_for_update=True, populate_existing=True)
        order = await session.get(Order, order.id, with_for_update=True, populate_existing=True)
        if (
            booking.status != "pending"
            or booking.reserved_until <= await session.scalar(select(func.now()))
            or order.provider_id not in (None, data["id"])
        ):
            raise ValueError("резерв уже закрыт")
        order.provider_id = data["id"]
        order.payment_url = url
    return url, booking.reserved_until


async def process_event(sessions, settings, event, pid):
    data = await request(settings, pid)
    if UUID(data["id"]) != UUID(pid):
        return
    if event == "refund.succeeded" and not Decimal(
        data.get("refunded_amount", {}).get("value", "0")
    ):
        raise RuntimeError("refund not reflected yet")
    async with sessions.begin() as session:
        if data.get("status") == "canceled":
            order = await session.scalar(select(Order).where(Order.provider_id == pid))
            if order:
                booking = await session.get(Booking, order.id, with_for_update=True)
                if booking.status == "pending":
                    booking.status = "expired"
        else:
            await reconcile(session, data)
