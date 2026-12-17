import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, SendMessage, SetMyCommands
from aiogram.types import Update
from aiogram.types import User as TelegramUser
from redis.asyncio import Redis

from app.config import Settings
from app.database.models import NotificationJob, Subscription, UserSettings
from app.database.repositories.users import count_users
from app.database.session import connect
from app.keyboards import cabinet_menu, main_menu
from app.main import create_dispatcher
from app.scheduler import JobRunner, claim, run_one
from app.services.users import register
from app.texts import CABINET, CLUB, MATERIALS, STUDY


def test_settings_and_keyboards():
    settings = Settings(_env_file=None, bot_token="123456:example")
    assert settings.openai_api_key is None
    assert settings.elevenlabs_api_key is None
    assert settings.yookassa_secret_key is None
    assert "123456:example" not in repr(settings)
    assert [[button.text for button in row] for row in main_menu().keyboard] == [
        [CLUB, MATERIALS],
        [STUDY, CABINET],
    ]
    assert main_menu().is_persistent
    (buttons,) = cabinet_menu(99, settings.support_url, False).inline_keyboard
    assert len(buttons) == 2
    assert buttons[0].url == "https://t.me/ryuwork"
    assert buttons[1].callback_data == "subscription:99"


@pytest.fixture
async def database():
    if os.getenv("POSTGRES_DB") != "verve_test":
        pytest.skip("set POSTGRES_DB=verve_test and migrate the isolated database")
    settings = Settings(_env_file=None)
    engine, sessions = connect(settings)
    try:
        yield sessions
    finally:
        await engine.dispose()


async def test_concurrent_registration_and_pro_preservation(database):
    telegram_id = 9010000001

    async def start(name, username=None):
        async with database() as session:
            return await register(
                session,
                TelegramUser(id=telegram_id, first_name=name, username=username, is_bot=False),
                "Europe/Moscow",
            )

    async with database() as session:
        baseline = await count_users(session)
    first, second = await asyncio.gather(start("first"), start("second"))
    assert first.id == second.id
    async with database.begin() as session:
        assert await count_users(session) == baseline + 1
        subscription = await session.get(Subscription, first.id)
        assert subscription.plan == "FREE"
        subscription.plan = "PRO"
        subscription.source = "fixture"
        subscription.expires_at = datetime.now(UTC) + timedelta(days=30)
        preferences = await session.get(UserSettings, first.id)
        preferences.enabled = True
    again = await start("updated", "updated_handle")
    assert (again.name, again.username) == ("updated", "updated_handle")
    assert again.created_at == first.created_at
    assert again.last_active_at > first.last_active_at
    async with database.begin() as session:
        assert (await session.get(Subscription, first.id)).plan == "PRO"
        assert (await session.get(UserSettings, first.id)).enabled
        await session.delete(await session.get(type(first), first.id))


async def test_job_retry_recovery_and_exclusive_claim(database):
    async with database.begin() as session:
        job = NotificationJob(
            type="test", dedupe_key="test:recovery", scheduled_at=datetime.now(UTC)
        )
        session.add(job)
        await session.flush()

    first, second = await asyncio.gather(claim(database), claim(database))
    assert sum(result is not None for result in (first, second)) == 1
    async with database.begin() as session:
        stored = await session.get(NotificationJob, job.id)
        stored.lease_until = datetime.now(UTC) - timedelta(seconds=1)

    fail = AsyncMock(side_effect=RuntimeError)
    await run_one(database, {"test": fail})
    fail.assert_awaited_once()
    async with database.begin() as session:
        stored = await session.get(NotificationJob, job.id)
        assert stored.status == "pending"
        assert stored.attempts == 2
        assert stored.scheduled_at > datetime.now(UTC)
        stored.scheduled_at = datetime.now(UTC) - timedelta(seconds=1)

    succeed = AsyncMock()
    await run_one(database, {"test": succeed})
    succeed.assert_awaited_once_with({})
    async with database.begin() as session:
        stored = await session.get(NotificationJob, job.id)
        assert stored.status == "done"
        assert stored.attempts == 3
        assert stored.lease_token is None
        await session.delete(stored)
        smoke = NotificationJob(
            type="smoke", dedupe_key="test:smoke", scheduled_at=datetime.now(UTC)
        )
        session.add(smoke)
        await session.flush()

    runner = JobRunner(database)
    runner.start()
    try:
        async with asyncio.timeout(10):
            while True:
                async with database() as session:
                    if (await session.get(NotificationJob, smoke.id)).status == "done":
                        break
                await asyncio.sleep(0.1)
    finally:
        await runner.stop()
        async with database.begin() as session:
            await session.delete(await session.get(NotificationJob, smoke.id))


async def test_telegram_routes_with_redis(database, monkeypatch):
    redis_url = os.getenv("VERVE_TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("set VERVE_TEST_REDIS_URL to an isolated Redis")
    admin_id = 9010000002
    user_id = 9010000003
    settings = Settings(
        _env_file=None,
        bot_token="123456:example",
        admin_ids={admin_id},
        callback_limit=50,
        app_env="test",
        ai_mock=True,
    )
    redis = Redis.from_url(redis_url)
    async with Bot(settings.bot_token.get_secret_value()).context() as bot:
        dispatcher = create_dispatcher(settings, redis, database, bot.id)
        send = AsyncMock(return_value=True)
        monkeypatch.setattr(bot.session, "make_request", send)
        update_id = 0

        async def feed(person, content, *, callback=False):
            nonlocal update_id
            update_id += 1
            sender = {"id": person, "is_bot": False, "first_name": "demo"}
            message = {
                "message_id": 611 if callback and content.endswith(":reply") else update_id,
                "date": 1700000000,
                "chat": {"id": person, "type": "private"},
                "from": sender,
            }
            if callback:
                payload = {
                    "callback_query": {
                        "id": str(update_id),
                        "from": sender,
                        "chat_instance": "test",
                        "data": content,
                        "message": message,
                    }
                }
            elif isinstance(content, dict):
                message.update(content)
                payload = {"message": message}
            else:
                message["text"] = content
                payload = {"message": message}
            send.reset_mock()
            await dispatcher.feed_update(
                bot,
                Update.model_validate(
                    {"update_id": update_id, **payload},
                    context={"bot": bot},
                ),
            )
            return [call.args[1] for call in send.await_args_list]

        try:
            # Run the commands and buttons through the actual dispatcher.
            for index, (command, phrase) in enumerate(
                [
                    ("/start", "Verve"),
                    ("/club", "клубы"),
                    (CLUB, "клубы"),
                    (MATERIALS, "материалы"),
                    ("/study", "занятий"),
                    (STUDY, "занятий"),
                    ("/settings", "настройки"),
                    ("/support", "@ryuwork"),
                    ("/cancel", "действия"),
                    ("/cabinet", "тариф: базовый"),
                    (CABINET, "тариф: базовый"),
                ]
            ):
                if index % 5 == 0:
                    await redis.delete(f"verve:{bot.id}:rate:{user_id}:message")
                (response,) = await feed(user_id, command)
                assert isinstance(response, SendMessage)
                assert phrase in response.text

            for person, data in [
                (user_id, f"admin:count:{admin_id}"),
                (admin_id, f"admin:count:{user_id}"),
                (user_id, f"subscription:{admin_id}"),
            ]:
                (response,) = await feed(person, data, callback=True)
                assert isinstance(response, AnswerCallbackQuery)
                assert response.show_alert
                assert "закрыт" in response.text or "недоступна" in response.text
            assert (
                "для подключения полной версии напиши владелице"
                in (await feed(user_id, f"subscription:{user_id}", callback=True))[1].text
            )
            assert "доступ закрыт" in (await feed(user_id, "/admin"))[0].text
            await redis.delete(f"verve:{bot.id}:rate:{admin_id}:message")
            assert "админ-панель" in (await feed(admin_id, "/admin"))[0].text
            assert (
                "пользователей:"
                in (await feed(admin_id, f"admin:count:{admin_id}", callback=True))[-1].text
            )
            assert (
                "Telegram ID"
                in (await feed(admin_id, f"admin:find:{admin_id}", callback=True))[-1].text
            )
            assert f"ID: {user_id}" in (await feed(admin_id, str(user_id)))[0].text
            await feed(admin_id, f"admin:find:{admin_id}", callback=True)
            assert "отменено" in (await feed(admin_id, "/cancel"))[0].text
            for _ in range(settings.message_limit - 3):
                await feed(admin_id, "/support")
            assert await feed(admin_id, "/admin") == []
            await redis.delete(f"verve:{bot.id}:rate:{admin_id}:message")
            welcome, commands = await feed(admin_id, "/start")
            assert isinstance(welcome, SendMessage)
            assert isinstance(commands, SetMyCommands)
            assert commands.scope.chat_id == admin_id
            assert commands.commands[-1].command == "admin"
            from sqlalchemy import delete

            from app.database.clubs import ClubSlot

            await redis.delete(f"verve:{bot.id}:rate:{user_id}:message")
            (denied,) = await feed(user_id, f"club:new:0:{user_id}", callback=True)
            assert denied.show_alert
            assert settings.openai_api_key is None
            ai_call = AsyncMock(side_effect=AssertionError("unexpected AI call"))
            with monkeypatch.context() as club_patch:
                club_patch.setattr("app.services.ai.AIService.call", ai_call)
                await feed(admin_id, f"club:new:0:{admin_id}", callback=True)
                date = (datetime.now(UTC) + timedelta(days=2)).strftime("%d.%m.%Y %H:%M UTC")
                for content in [
                    "EN",
                    "demo",
                    "description",
                    date,
                    "a2",
                    "120,50",
                    "1",
                    {"photo": [dict(file_id="photo", file_unique_id="photo", width=10, height=10)]},
                    "workbook",
                    "https://example.org/secret",
                ]:
                    await redis.delete(f"verve:{bot.id}:rate:{admin_id}:message")
                    responses = await feed(admin_id, content)
                    if content == "workbook":
                        assert "https://" in responses[-1].text
                publish = responses[-1].reply_markup.inline_keyboard[0][0].callback_data
                slot_id = int(publish.split(":")[2])
                try:
                    await feed(admin_id, publish, callback=True)
                    listing = await feed(user_id, f"club:list:EN:{user_id}", callback=True)
                    assert "120.50" in listing[-1].caption
                    assert "secret" not in listing[-1].caption
                    await feed(admin_id, f"club:cancel:{slot_id}:{admin_id}", callback=True)
                    async with database() as session:
                        assert (await session.get(ClubSlot, slot_id)).status == "cancelled"
                finally:
                    async with database.begin() as session:
                        await session.execute(delete(ClubSlot).where(ClubSlot.id == slot_id))
            ai_call.assert_not_called()
            from types import SimpleNamespace

            from sqlalchemy import select

            from app.database.repositories.users import find_user
            from app.database.study import Binding
            from app.services.digests import delivery, schedule

            async def click(action):
                return (await feed(user_id, f"s:{user_id}:{action}", callback=True))[-1]

            assert "язык" in (await click("setup")).text
            assert "уровень" in (await click("language:FR")).text
            assert "время" in (await click("level:3")).text
            assert "калининград" in str((await click("cities:0")).reply_markup)
            assert "берлин" in str((await click("cities:1")).reply_markup)
            assert "Tokyo" in str((await feed(user_id, "tokyo"))[-1].reply_markup)
            assert "Tokyo" in (await click("zone:Asia/Tokyo")).text
            assert "выбери" in (await click("zone:Fake/Zone")).text
            assert "проверь" in (await feed(user_id, "25:00"))[-1].text
            assert "00:00 · Tokyo" in (await feed(user_id, "0:00"))[-1].text
            await schedule(database)
            async with database() as session:
                profile = await find_user(session, user_id)
                assert profile.timezone == "Asia/Tokyo"
                job = await session.scalar(
                    select(NotificationJob)
                    .filter_by(type="digest")
                    .where(NotificationJob.dedupe_key.like(f"digest:{profile.id}:%"))
                )
            await delivery(database, bot)(job.payload)
            send.return_value = SimpleNamespace(message_id=611)
            day = job.payload["day"]
            assert "[демо]" in (await click(f"read:FR:{day}")).text
            async with database() as session:
                assert await session.get(Binding, (user_id, 611))
            await redis.delete(f"verve:ai:rate:{user_id}")
            reply = {
                "text": "Les oiseaux chantent.",
                "reply_to_message": {
                    "message_id": 611,
                    "date": 1700000000,
                    "chat": {"type": "private", "id": user_id},
                },
            }
            for _ in range(2):
                feedback, nav = await feed(user_id, reply)
                assert "[демо]" in feedback.text
                assert "✅" in nav.reply_markup.inline_keyboard[0][0].text
            async with database.begin() as session:
                await session.delete(await session.get(NotificationJob, job.id))
            assert "напиши ответ" in (await click("reply")).text
            assert "[демо]" in (await feed(user_id, "Les oiseaux chantent."))[0].text
            assert "язык" in (await feed(user_id, f"trial:{user_id}", callback=True))[-1].text
            await click("language:FR")
            assert "тем" in (await click("level:4")).text
            for action in ("topic:1", "topic:2", "page:2", "topic:24"):
                await click(action)
            assert "второй" in (await click("done")).text
            await click("finish")
            assert "10:00 · Tokyo" in (await feed(user_id, "10:00"))[-1].text
            from app.database.study import AudioCache
            from app.services.tts import DemoSpeech

            await redis.delete(f"verve:{bot.id}:rate:{user_id}:message", f"verve:ai:rate:{user_id}")
            assert "вокабуляр" in (await click("vocab")).text
            assert "пришли" in (await click("add")).text
            assert "здравствуйте" in (await feed(user_id, "bonjour"))[-1].text
            assert "выбери" in (await click("words:0")).text
            await redis.delete(f"verve:ai:rate:{user_id}")
            monkeypatch.setattr(DemoSpeech, "speak", AsyncMock(return_value=b"ID3" + bytes(500)))

            async def telegram_result(bot, method, **kwargs):
                if method.__api_method__ == "sendVoice":
                    return SimpleNamespace(message_id=612, voice=SimpleNamespace(file_id="demo-fr"))
                return SimpleNamespace(message_id=613)

            send.side_effect = telegram_result
            assert "лексика" in (await click(f"audio:FR:{day}")).text
            send.side_effect = None
            async with database.begin() as session:
                for mid in (612, 613):
                    assert await session.get(Binding, (user_id, mid))
                await session.execute(delete(AudioCache).where(AudioCache.file_id == "demo-fr"))
            async with database.begin() as session:
                await session.execute(
                    delete(NotificationJob).where(
                        NotificationJob.dedupe_key.like(f"trial:{profile.id}:%")
                    )
                )
            settings.callback_limit = 5
            await redis.delete(f"verve:{bot.id}:rate:{user_id}:callback")
            for _ in range(5):
                assert "позже" in (await click("later")).text
            assert "подожди" in (await click("later")).text
            assert "ryuwork" in (await feed(user_id, "/support"))[-1].text
        finally:
            await redis.delete(
                *(
                    f"verve:{bot.id}:rate:{person}:{kind}"
                    for person in (admin_id, user_id)
                    for kind in ("message", "callback")
                )
            )
            await dispatcher.storage.close()
            async with database.begin() as session:
                from app.database.repositories.users import find_user

                for person in (user_id, admin_id):
                    profile = await find_user(session, person)
                    if profile:
                        await session.delete(profile)


async def test_trial_quota_and_manual_grant(database):
    from app.database.models import User, UserLanguage
    from app.services.access import active_languages
    from app.services.subscriptions import consume, grant

    async with database() as session:
        user = User(telegram_id=9020000000, name="trial", timezone="Europe/Moscow")
        session.add(user)
        await session.flush()
        sub = Subscription(user_id=user.id, plan="FREE", source="registration", status="active")
        session.add(sub)
        await session.flush()
        for feature, limit in (("translation", 30), ("detector", 15)):
            for _ in range(limit):
                assert await consume(session, user, feature)
            assert not await consume(session, user, feature)
        assert not await consume(session, user, "audio")
        assert await consume(session, user, "card_tts")
        assert await grant(session, user, "trial", "trial:fixture")
        await session.flush()
        assert sub.expires_at - sub.starts_at == timedelta(hours=96)
        assert not await grant(session, user, "trial", "trial:fixture")
        end = sub.expires_at
        for language in ("EN", "ZH"):
            session.add(UserLanguage(user_id=user.id, language=language, level=1))
        assert await active_languages(session, user) == ("EN", "ZH")
        assert await grant(session, user, "manual", "manual:fixture", 7)
        assert not await grant(session, user, "manual", "manual:fixture", 7)
        assert sub.expires_at == end + timedelta(days=30)
        sub.starts_at = datetime.now(UTC) - timedelta(days=30)
        sub.expires_at = datetime.now(UTC)
        await session.flush()
        assert not await consume(session, user, "dialog")
        assert await active_languages(session, user) == ()


async def test_parallel_grants_and_job_delivery(database):
    from uuid import uuid4

    from sqlalchemy import delete, select

    from app.database.models import User
    from app.services.notifications import EXPIRED, subscription_handler
    from app.services.subscriptions import grant

    async with database.begin() as session:
        user = User(telegram_id=9020000001, name="payment", timezone="UTC")
        session.add(user)
        await session.flush()
        session.add(
            Subscription(user_id=user.id, plan="FREE", source="registration", status="active")
        )

    async def activate(op):
        async with database.begin() as session:
            return await grant(session, user, "manual", op, 7)

    a, b = uuid4().hex, uuid4().hex
    try:
        results = await asyncio.gather(activate(a), activate(a), activate(b))
        assert results.count(True) == 2
        async with database.begin() as session:
            sub = await session.get(Subscription, user.id)
            assert timedelta(days=59) < sub.expires_at - datetime.now(UTC) <= timedelta(days=60)
            jobs = (
                await session.scalars(
                    select(NotificationJob).where(
                        NotificationJob.payload["user_id"].as_integer() == user.id
                    )
                )
            ).all()
            stale = next(j.payload for j in jobs if j.status == "done")
            expiry = next(
                j for j in jobs if j.status == "pending" and j.payload["event"] == "expiry"
            )
            now = datetime.now(UTC)
            sub.starts_at = now - timedelta(days=30)
            sub.expires_at = now
            expiry.payload = {**expiry.payload, "end": now.isoformat()}
        bot = AsyncMock()
        deliver = subscription_handler(database, bot)
        await deliver(stale)
        bot.send_message.assert_not_called()
        await deliver(expiry.payload)
        await deliver(expiry.payload)
        bot.send_message.assert_awaited_once_with(user.telegram_id, EXPIRED, reply_markup=None)
        async with database() as session:
            assert (await session.get(Subscription, user.id)).plan == "FREE"
    finally:
        async with database.begin() as session:
            await session.execute(
                delete(NotificationJob).where(
                    NotificationJob.payload["user_id"].as_integer() == user.id
                )
            )
            await session.delete(await session.get(User, user.id))


async def test_manual_revoke(database):
    from app.database.models import User
    from app.services.subscriptions import consume, grant, revoke

    async with database() as session:
        user = User(telegram_id=9020000002, name="test", timezone="UTC")
        session.add(user)
        await session.flush()
        sub = Subscription(user_id=user.id, plan="FREE", source="registration", status="active")
        session.add(sub)
        await grant(session, user, "trial", "trial:test-revoke")
        start, end = sub.starts_at.isoformat(), sub.expires_at.isoformat()
        await grant(session, user, "manual", "extend:test-revoke", 7)
        assert not await revoke(session, user, start, end, "stale", 7)
        start, end = sub.starts_at.isoformat(), sub.expires_at.isoformat()
        assert await revoke(session, user, start, end, "remove", 7)
        assert not await revoke(session, user, start, end, "remove", 7)
        assert not await consume(session, user, "audio")
        assert sub.plan == "FREE"
        await session.refresh(user)
        assert user.trial_claimed_at


async def test_last_club_seat_and_payment_replay(database, monkeypatch):
    from uuid import uuid4

    from sqlalchemy import delete, func, select

    from app import payments
    from app.database.clubs import Booking, ClubSlot, Order, Payment, Waitlist
    from app.database.models import User
    from app.services.clubs import change_slot, delivery, reconcile, reserve, waitlist

    async with database.begin() as s:
        users = [
            User(telegram_id=i, name="fixture", timezone="UTC") for i in (9020000011, 9020000012)
        ]
        slot = ClubSlot(
            language="EN",
            topic="test",
            description="test",
            levels="a2",
            timezone="UTC",
            starts_at=datetime.now(UTC) + timedelta(days=1),
            price=12000,
            capacity=1,
            photo="test",
            workbook="test",
            workbook_kind="text",
            meeting_url="https://example.org",
            status="published",
        )
        s.add_all([slot, *users])

    async def attempt(uid):
        try:
            async with database.begin() as s:
                return (await reserve(s, slot.id, uid)).id
        except ValueError as error:
            assert str(error) == "все места заняты"
            return None

    try:
        results = await asyncio.gather(*(attempt(user.id) for user in users))
        assert results.count(None) == 1
        oid = next(value for value in results if value)
        event = dict(
            id=uuid4().hex,
            status="succeeded",
            paid=True,
            metadata={"order_id": str(oid)},
            amount={"currency": "RUB", "value": "120.00"},
        )
        async with database.begin() as s:
            await waitlist(s, users[0].id, "FR")
            await waitlist(s, users[0].id, "FR")
            assert (
                await s.scalar(
                    select(func.count())
                    .select_from(Waitlist)
                    .where(Waitlist.user_id == users[0].id)
                )
                == 1
            )
            await reconcile(s, {**event, "amount": {"currency": "RUB", "value": "1.00"}})
            assert (await s.get(Booking, oid)).status == "pending"
        monkeypatch.setattr(payments, "request", AsyncMock(return_value=event))
        await payments.process_event(database, None, "payment.succeeded", event["id"])
        await payments.process_event(database, None, "payment.succeeded", event["id"])
        async with database.begin() as s:
            await reconcile(s, event)
            assert (await s.get(Booking, oid)).status == "paid"
            jobs = select(NotificationJob.type).where(
                NotificationJob.payload["booking"].astext == str(oid)
            )
            assert len((await s.scalars(jobs)).all()) == 3
            job = await s.scalar(
                select(NotificationJob).where(
                    NotificationJob.payload["booking"].astext == str(oid),
                    NotificationJob.payload["event"].astext == "workbook",
                )
            )
            reminder_query = select(NotificationJob).where(
                NotificationJob.payload["booking"].astext == str(oid),
                NotificationJob.payload["event"].astext == "reminder",
                NotificationJob.status == "pending",
            )
            initial = await s.scalar(reminder_query)
            assert initial.scheduled_at == slot.starts_at - timedelta(minutes=15)
            await change_slot(s, slot.id, datetime.now(UTC) + timedelta(minutes=10))
        bot = AsyncMock()
        await run_one(database, {"club": delivery(database, bot)})
        await delivery(database, bot)(job.payload)
        bot.send_message.assert_awaited_once()
        assert bot.send_message.await_args.args[1] == "test"
        async with database.begin() as s:
            reminder = (await s.scalars(reminder_query)).one()
            assert (await s.get(NotificationJob, job.id)).status == "done"
            reminder.status = "running"
            reminder.scheduled_at = datetime.now(UTC) - timedelta(minutes=2)
            reminder.lease_until = datetime.now(UTC) - timedelta(minutes=1)
            reminder.lease_token = uuid4()
        restarted_bot = AsyncMock()
        await run_one(database, {"club": delivery(database, restarted_bot)})
        restarted_bot.send_message.assert_awaited_once()
        text = restarted_bot.send_message.await_args.args[1]
        assert slot.meeting_url in text and "words/phrases" not in text
        async with database.begin() as s:
            assert (await s.get(NotificationJob, reminder.id)).status == "done"
            await change_slot(s, slot.id)
            assert (await s.get(Payment, event["id"])).status == "review"
            await reconcile(s, {**event, "refunded_amount": event["amount"]})
            assert (await s.get(Booking, oid)).status == "refunded"
    finally:
        async with database.begin() as s:
            bookings = (await s.scalars(select(Booking.id).where(Booking.slot_id == slot.id))).all()
            await s.execute(
                delete(NotificationJob).where(
                    NotificationJob.payload["booking"].astext.in_([str(b) for b in bookings])
                )
            )
            await s.execute(delete(Payment).where(Payment.order_id.in_(bookings)))
            await s.execute(delete(Order).where(Order.id.in_(bookings)))
            await s.execute(delete(Booking).where(Booking.slot_id == slot.id))
            await s.execute(delete(Waitlist).where(Waitlist.user_id.in_([u.id for u in users])))
            await s.delete(await s.get(ClubSlot, slot.id))
            await s.execute(delete(User).where(User.id.in_([u.id for u in users])))


async def test_late_payment_and_redirect(database, monkeypatch):
    from uuid import uuid4

    from app import payments
    from app.database.clubs import Booking, ClubSlot, Order, Payment
    from app.database.models import User
    from app.services.clubs import change_slot, reconcile, reserve

    async with database() as session:
        now = datetime.now(UTC)
        slot = ClubSlot(
            language="EN",
            topic="late",
            description="test",
            levels="b1",
            starts_at=now + timedelta(days=1),
            timezone="UTC",
            price=5000,
            capacity=1,
            photo="photo",
            workbook="file",
            workbook_kind="document",
            meeting_url="https://example.org/",
            status="published",
        )
        users = [
            User(telegram_id=i, name="fixture", timezone="UTC") for i in (9020000051, 9020000052)
        ]
        session.add_all([slot, *users])
        await session.flush()
        first = await reserve(session, slot.id, users[0].id)
        assert (await reserve(session, slot.id, users[0].id)).id == first.id
        booking = await session.get(Booking, first.id)
        booking.reserved_until = now - timedelta(seconds=1)
        second = await reserve(session, slot.id, users[1].id)
        event = dict(
            id=str(uuid4()),
            status="succeeded",
            paid=True,
            metadata={"order_id": str(first.id)},
            amount={"currency": "RUB", "value": "50.00"},
        )
        await reconcile(session, event)
        assert (await session.get(Payment, event["id"])).status == "review"
        assert booking.status == "expired"
        await change_slot(session, slot.id)
        event.update(id=str(uuid4()), metadata={"order_id": str(second.id)})
        await reconcile(session, event)
        assert (await session.get(Payment, event["id"])).status == "review"

    settings = Settings(
        _env_file=None,
        base_url="https://example.org",
        yookassa_shop_id="fixture",
        yookassa_secret_key="fixture",
    )

    async def create(settings, *, order):
        return dict(
            id=str(uuid4()),
            amount={"currency": "RUB", "value": "50.00"},
            metadata={"order_id": str(order.id)},
            confirmation={"confirmation_url": "https://example.org/pay"},
        )

    request = AsyncMock(side_effect=create)
    monkeypatch.setattr(payments, "request", request)
    async with database.begin() as session:
        user = User(telegram_id=9020000053, name="fixture", timezone="UTC")
        slot = ClubSlot(
            language="EN",
            topic="pay",
            description="test",
            levels="b1",
            starts_at=now + timedelta(days=1),
            timezone="UTC",
            price=5000,
            capacity=1,
            photo="photo",
            workbook="file",
            workbook_kind="document",
            meeting_url="https://example.org/",
            status="published",
        )
        session.add_all([user, slot])
    from sqlalchemy import delete, select

    try:
        async with database() as session:
            result = await payments.checkout(session, settings, slot.id, user.id)
            assert result[0] == "https://example.org/pay"
            assert await payments.checkout(session, settings, slot.id, user.id) == result
            request.assert_awaited_once()
            assert (
                await session.scalar(select(Booking.status).where(Booking.slot_id == slot.id))
                == "pending"
            )
            pid = await session.scalar(
                select(Order.provider_id)
                .join(Booking, Order.id == Booking.id)
                .where(Booking.slot_id == slot.id)
            )
        lookup = AsyncMock(return_value={"id": pid, "status": "pending", "paid": False})
        monkeypatch.setattr(payments, "request", lookup)
        await payments.process_event(database, settings, "payment.succeeded", pid)
        lookup.assert_awaited_once_with(settings, pid)
        async with database() as session:
            assert (
                await session.scalar(select(Booking.status).where(Booking.slot_id == slot.id))
                == "pending"
            )
        lookup.return_value = {"id": pid, "status": "canceled"}
        for _ in range(2):
            await payments.process_event(database, settings, "payment.canceled", pid)
        async with database() as session:
            assert (
                await session.scalar(select(Booking.status).where(Booking.slot_id == slot.id))
                == "expired"
            )
    finally:
        async with database.begin() as session:
            oid = await session.scalar(select(Booking.id).where(Booking.slot_id == slot.id))
            await session.execute(
                delete(NotificationJob).where(NotificationJob.payload["booking"].astext == str(oid))
            )
            await session.execute(delete(Order).where(Order.id == oid))
            await session.execute(delete(Booking).where(Booking.slot_id == slot.id))
            await session.delete(await session.get(ClubSlot, slot.id))
            await session.delete(await session.get(User, user.id))


@pytest.mark.parametrize("language", ["EN", "FR", "DE", "ES", "ZH"])
async def test_club_reminder_without_selection(language):
    from types import SimpleNamespace

    from app.services.clubs import send_club_message
    from app.services.workbook import parse_step

    now = datetime.now(UTC)
    document = SimpleNamespace(file_id="opaque-id", file_size=1024)
    fields = parse_step("workbook", SimpleNamespace(document=document, text=None), {})
    assert fields == {"workbook": document.file_id, "workbook_kind": "document"}
    slot = SimpleNamespace(
        **fields,
        language=language,
        starts_at=now + timedelta(minutes=15),
        meeting_url="https://example.org/meeting",
    )
    bot = AsyncMock()
    await send_club_message(bot, 42, "workbook", slot, now)
    bot.send_document.assert_awaited_once_with(42, document.file_id)
    await send_club_message(bot, 42, "reminder", slot, now)
    bot.send_message.assert_awaited_once()
    text = bot.send_message.await_args.args[1]
    assert "15" in text and slot.meeting_url in text and document.file_id not in text
    assert not any(term in text for term in ("5 cool", "cinq", "fünf", "cinco", "五个"))
