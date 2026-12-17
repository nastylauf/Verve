import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from aiogram.types import User as Person
from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import delete, select

from app.api import Admission
from app.config import Settings
from app.database.clubs import Booking, ClubSlot, Order
from app.database.models import NotificationJob, User, UserSettings
from app.database.session import connect
from app.database.study import Analytics, Binding, Completion, Digest, Usage, Word
from app.services.ai import AIService, Article, Feedback, Unavailable
from app.services.clubs import reserve
from app.services.digests import delivery, schedule
from app.services.study import answer, configure, open_article, resume, today, validate_article
from app.services.subscriptions import grant
from app.services.timezones import find_cities, parse_schedule
from app.services.users import register


def test_local_schedule():
    assert parse_schedule("9:30", "Europe/Moscow") == ("09:30", "Europe/Moscow")
    assert parse_schedule("10:00 Europe/Berlin", "UTC") == ("10:00", "Europe/Berlin")
    assert "Europe/Moscow" in find_cities("Москва")
    assert "America/New_York" in find_cities("New York")


@pytest.fixture
async def lab():
    if os.getenv("POSTGRES_DB") != "verve_test" or not os.getenv("VERVE_TEST_REDIS_URL"):
        pytest.skip("isolated services required")
    c = Settings(_env_file=None, app_env="test", ai_mock=True, ai_interval=1)
    engine, db = connect(c)
    redis = Redis.from_url(os.environ["VERVE_TEST_REDIS_URL"])
    ai = AIService(c, redis, db)
    users = []
    try:
        for i in range(2):
            async with db() as s:
                users.append(
                    await register(
                        s, Person(id=uuid4().int % 10**12, first_name="test", is_bot=False), "UTC"
                    )
                )
        yield db, ai, users
    finally:
        async with db.begin() as s:
            for u in users:
                await s.execute(
                    delete(NotificationJob).where(
                        NotificationJob.dedupe_key.like(f"digest:{u.id}:%")
                        | (NotificationJob.payload["user_id"].astext == str(u.id))
                    )
                )
                await s.execute(delete(User).where(User.id == u.id))
            await s.execute(delete(Usage).where(Usage.model == "mock"))
        await redis.aclose()
        await engine.dispose()


async def test_shared_cache_reply_and_owner(lab):
    db, ai, users = lab
    one, two = users
    day = today(one)
    async with db.begin() as s:
        for u in users:
            await configure(s, u, {"EN": [2, None]}, "09:00", "UTC")
    ai.provider.generate = AsyncMock(wraps=ai.provider.generate)

    async def read(u):
        async with db() as s:
            return await open_article(s, u, "EN", day, ai)

    (a, body), (b, other) = await asyncio.gather(read(one), read(two))
    assert body == other and "<b>" in body and a.id != b.id and a.content == b.content
    assert (await read(one))[0].id == a.id
    assert ai.provider.generate.await_count <= 1
    async with db.begin() as s:
        assert len((await s.scalars(select(Word).filter_by(user_id=one.id))).all()) == 5
        s.add(Binding(chat=one.telegram_id, message=99, task=a.id))
    async with db() as s:
        with pytest.raises(ValueError):
            await answer(s, two, one.telegram_id, 99, "test", ai)
        await ai.redis.delete(f"verve:ai:rate:{one.telegram_id}")
        ai.provider.generate = AsyncMock(
            return_value=(
                '{"feedback":"ok","errors":['
                '{"original":"dont","correction":"don’t"},'
                '{"original":"he go","correction":"he goes"}],"good":[],"repetitions":[]}',
                80,
                40,
            )
        )
        for _ in range(2):
            assert await answer(s, one, one.telegram_id, 99, "dont he go", ai) == "ok"
        ai.provider.generate.assert_awaited_once()
        assert await s.get(Completion, a.id)
        assert len((await s.get(Analytics, a.id)).data["errors"]) == 1


async def test_plans_calendar_pause(lab):
    db, ai, users = lab
    now = datetime(2026, 3, 29, 0, 45, tzinfo=UTC)

    async def save(u, choices, at=now):
        async with db.begin() as s:
            await configure(s, u, choices, "00:00", "Europe/Berlin", at)

    u = users[0]
    await save(u, {"EN": [2, None]})
    with pytest.raises(ValueError):
        await save(u, {"DE": [3, None]}, now + timedelta(hours=21))
    await save(u, {"DE": [3, None]}, now + timedelta(hours=22))
    with pytest.raises(ValueError):
        await save(u, {"DE": [3, None], "EN": [2, None]})
    choices = {"DE": [3, [1, 2, 3]], "ZH": [2, []]}
    for user in users:
        async with db.begin() as s:
            await grant(s, user, "trial", f"trial:{user.id}")
        await save(user, choices, now + timedelta(days=2))
    with pytest.raises(ValueError):
        await save(u, {"DE": [3, []], "ZH": [2, []]}, now + timedelta(days=8))
    await save(u, {"DE": [3, []], "ZH": [2, []]}, now + timedelta(days=9))
    tasks = []
    day = today(u)
    for user in users:
        async with db() as s:
            task, body = await open_article(s, user, "ZH", day, ai)
            assert "huāyuán" in body
            tasks.append(task.content)
    assert len(set(tasks)) == 2
    async with db.begin() as s:
        for i in range(1, 6):
            s.add(
                Digest(
                    user_id=u.id,
                    day=day - timedelta(days=i),
                    sent=True,
                    opened=False,
                    pro=True,
                    pause=False,
                )
            )
    await schedule(db)
    await schedule(db)
    async with db() as s:
        job = (
            await s.scalars(select(NotificationJob).filter_by(dedupe_key=f"digest:{u.id}:{day}"))
        ).one()
    bot = AsyncMock()
    for _ in range(2):
        await delivery(db, bot)(job.payload)
    bot.send_message.assert_awaited_once()
    async with db() as s:
        assert (await s.get(UserSettings, u.id)).paused
        await s.commit()
        with pytest.raises(ValueError):
            await open_article(s, u, "DE", day, ai)
        async with s.begin():
            await resume(s, u)
        assert not (await s.get(UserSettings, u.id)).paused


async def test_load_and_emergency(lab):
    db, ai, users = lab
    gate = asyncio.Event()
    generate = ai.provider.generate

    async def hold(payload):
        await gate.wait()
        return await generate(payload)

    ai.provider.generate = hold
    uid = users[0].telegram_id

    async def run(i):
        return await ai.call(uid + i, Feedback, "check", {})

    requests = [asyncio.create_task(run(i)) for i in range(100)]
    try:
        async with asyncio.timeout(5):
            while sum(t.done() for t in requests) < 90:
                await asyncio.sleep(0.01)
        assert await ai.redis.zcard("verve:ai:running") == 2
        assert await ai.redis.zcard("verve:ai:total") == 10
        with pytest.raises(Unavailable):
            await run(0)
    finally:
        gate.set()
        results = await asyncio.gather(*requests, return_exceptions=True)
    assert sum(isinstance(r, Feedback) for r in results) == 10
    assert sum(isinstance(r, Unavailable) for r in results) == 90
    await ai.redis.set("verve:ai:off", 1, ex=5)
    try:
        with pytest.raises(Unavailable):
            await run(110)
    finally:
        await ai.redis.delete("verve:ai:off")


async def test_atomic_budget_and_rate(lab):
    db, ai, users = lab
    c = ai.cfg
    c.ai_input_price = c.ai_output_price = 1000000
    c.ai_daily_budget = c.ai_input_tokens + c.ai_output_tokens
    uid = users[0].telegram_id
    await ai.call(uid, Feedback, "", {})
    with pytest.raises(Unavailable, match="много"):
        await ai.call(uid, Feedback, "", {})
    async with db() as s:
        row = await s.scalar(select(Usage).filter_by(model="mock"))
        assert row.cost == 180 and row.reserved == 18400
    with pytest.raises(Unavailable):
        await ai.call(uid + 1, Feedback, "", {})
    c.ai_daily_budget += 180
    results = await asyncio.gather(*(ai.reserve("test") for _ in range(8)), return_exceptions=True)
    assert sum(isinstance(n, int) for n in results) == 1


async def test_errors(lab):
    db, ai, users = lab
    uid = users[0].telegram_id
    ai.cfg.ai_mock = False
    with pytest.raises(Unavailable):
        await ai.call(uid, Feedback, "", {})
    ai.cfg.ai_mock = True
    with pytest.raises(ValueError):
        AIService(Settings(_env_file=None, ai_mock=True), ai.redis, db)
    ai.provider.generate = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(Unavailable):
        await ai.call(uid, Feedback, "", {})
    assert ai.provider.generate.await_count == 2
    ai.provider.generate = AsyncMock(return_value=("bad json", 1, 2))
    with pytest.raises(Unavailable):
        await ai.call(uid + 1, Feedback, "", {})
    with pytest.raises(Unavailable):
        await ai.call(uid + 2, Feedback, "", {"text": "x" * 20000})
    ai.provider.generate.assert_awaited_once()
    with pytest.raises(Unavailable):
        validate_article(
            Article(
                text="大家好" * 40, words=list("大家好") + ["大家", "家好"], questions=["谁？"]
            ),
            "ZH",
        )


async def test_webhook_admission():
    gate = Admission()
    c = Settings(_env_file=None, webhook_parallel=1, webhook_per_second=2)
    async with gate.accept(c):
        with pytest.raises(HTTPException) as e:
            async with gate.accept(c):
                pytest.fail()
        assert e.value.status_code == 503
    async with gate.accept(c):
        pass
    with pytest.raises(HTTPException):
        async with gate.accept(c):
            pytest.fail()


async def test_different_slots(lab):
    db, ai, users = lab
    uid = users[0].id
    async with db.begin() as s:
        slots = [
            ClubSlot(
                language="EN",
                topic="test",
                description="test",
                levels="b1",
                starts_at=datetime.now(UTC) + timedelta(days=1),
                timezone="UTC",
                price=5000,
                photo="photo",
                workbook="file",
                workbook_kind="document",
                meeting_url="https://example.org/",
                status="published",
            )
            for _ in range(2)
        ]
        s.add_all(slots)

    async def book(slot):
        async with db.begin() as s:
            return await reserve(s, slot.id, uid)

    results = await asyncio.gather(*(book(slot) for slot in slots), return_exceptions=True)
    async with db.begin() as s:
        for oid in await s.scalars(select(Booking.id).filter_by(user_id=uid)):
            await s.execute(
                delete(NotificationJob).where(NotificationJob.dedupe_key.contains(str(oid)))
            )
            await s.execute(delete(Order).where(Order.id == oid))
        await s.execute(delete(Booking).where(Booking.user_id == uid))
        for slot in slots:
            await s.delete(await s.get(ClubSlot, slot.id))
    assert sum(isinstance(r, Order) for r in results) == 1
    assert any("неоплаченная" in str(r) for r in results)


async def test_user_exclusion_before_global_limit(lab):
    db, ai, users = lab
    entered = asyncio.Event()
    release = asyncio.Event()
    generate = ai.provider.generate

    async def hold(payload):
        entered.set()
        await release.wait()
        return await generate(payload)

    ai.provider.generate = hold
    uid = users[0].telegram_id
    task = asyncio.create_task(ai.call(uid, Feedback, "", {}))
    try:
        async with asyncio.timeout(5):
            await entered.wait()
        await ai.redis.delete(f"verve:ai:rate:{uid}")
        with pytest.raises(Unavailable, match="много"):
            await ai.call(uid, Feedback, "", {})
        assert await ai.redis.zcard("verve:ai:running") == 1
    finally:
        release.set()
        await task


@pytest.mark.parametrize(
    "status,code",
    [
        (200, None),
        (401, None),
        (429, "insufficient_quota"),
        (429, "rate_limit_exceeded"),
        (503, None),
    ],
)
async def test_provider_http(monkeypatch, status, code):
    from unittest.mock import MagicMock

    from app.services.ai import BUSY, OFF, OpenAIProvider, Temporary

    client = MagicMock()
    client.return_value.__aenter__.return_value.post = MagicMock()
    resp = client.return_value.__aenter__.return_value.post.return_value.__aenter__.return_value
    resp.status = status
    resp.json = AsyncMock(
        return_value=dict(
            error=dict(code=code),
            choices=[dict(message=dict(content="{}"))],
            usage=dict(prompt_tokens=5, completion_tokens=2),
        )
    )
    monkeypatch.setattr("app.services.ai.aiohttp.ClientSession", client)
    provider = OpenAIProvider("test")
    if status == 200:
        assert await provider.generate({}) == ("{}", 5, 2)
    else:
        with pytest.raises(Temporary if status == 503 else Unavailable) as error:
            await provider.generate({})
        if status == 429:
            assert str(error.value) == (OFF if code == "insufficient_quota" else BUSY)


async def test_lost_lease_blocks_provider(lab):
    db, ai, users = lab
    ai.cfg.ai_input_price = ai.cfg.ai_output_price = 1
    ai.cfg.ai_daily_budget = 1
    uid = users[0].telegram_id
    reserve = ai.reserve

    async def lose_lease(name):
        rid = await reserve(name)
        await ai.redis.delete(f"verve:ai:user:{uid}")
        return rid

    ai.reserve = AsyncMock(side_effect=lose_lease)
    ai.provider.generate = AsyncMock()
    with pytest.raises(Unavailable):
        await ai.call(uid, Feedback, "", {})
    ai.provider.generate.assert_not_awaited()
    async with db() as s:
        usage = await s.scalar(select(Usage).order_by(Usage.id.desc()).limit(1))
        assert (usage.reserved, usage.cost, usage.status) == (1, 0, "cancelled")


async def test_control_outage(lab):
    from redis.exceptions import ConnectionError
    from sqlalchemy.exc import OperationalError

    _, ai, users = lab
    ai.provider.generate = AsyncMock()
    ai.reserve = AsyncMock(side_effect=OperationalError("", {}, Exception()))
    with pytest.raises(Unavailable):
        await ai.call(users[0].telegram_id, Feedback, "", {})
    ai.reserve.assert_awaited_once()
    ai.redis = AsyncMock()
    ai.redis.exists.side_effect = ai.redis.eval.side_effect = ConnectionError()
    with pytest.raises(Unavailable):
        await ai.call(users[1].telegram_id, Feedback, "", {})
    ai.provider.generate.assert_not_awaited()


@pytest.mark.parametrize("lang", ["EN", "DE", "FR", "ES", "ZH"])
async def test_demo_languages(lang):
    import json

    from app.services.ai import MockAIProvider

    raw, _, _ = await MockAIProvider().generate(
        {
            "response_format": {"json_schema": {"name": "Article"}},
            "messages": [{}, {"content": json.dumps({"language": lang})}],
        }
    )
    article = Article.model_validate_json(raw)
    validate_article(article, lang)
    assert "что" not in article.questions[0]
    if lang == "ZH":
        article.questions[0] = "花园 (huāyuán) 里 (li) 有 (yǒu) 什么 (shénme)？"
        with pytest.raises(Unavailable):
            validate_article(article, lang)


async def test_webhook_retry_and_body_limit(monkeypatch):
    import json
    from types import SimpleNamespace

    from starlette.requests import Request

    from app import api

    pid = str(uuid4())
    cfg = Settings(_env_file=None, webhook_parallel=1)
    monkeypatch.setattr(api.app, "state", SimpleNamespace(settings=cfg, sessions=None))
    monkeypatch.setattr(api, "configured", lambda _: True)
    monkeypatch.setattr(api, "admission", Admission())
    process = AsyncMock()
    monkeypatch.setattr(api, "process_event", process)

    def request(body):
        return Request(
            {"type": "http"},
            AsyncMock(return_value={"type": "http.request", "body": body, "more_body": False}),
        )

    notice = json.dumps(dict(event="payment.succeeded", object=dict(id=pid))).encode()
    async with api.admission.accept(cfg):
        with pytest.raises(HTTPException) as overload:
            await api.receive(request(notice))
        assert overload.value.status_code == 503 and overload.value.headers["Retry-After"] == "1"
    for body, status in [(b"bad", 400), (b"x" * 262145, 413)]:
        with pytest.raises(HTTPException) as err:
            await api.receive(request(body))
        assert err.value.status_code == status
    process.assert_not_awaited()
    assert await api.receive(request(notice)) == {}
    process.assert_awaited_once_with(None, cfg, "payment.succeeded", pid)


async def test_disabled_no_key_and_invalid_settings(lab):
    db, ai, users = lab
    cfg = Settings(
        _env_file=None,
        openai_api_key=None,
        ai_input_price=1,
        ai_output_price=1,
        ai_daily_budget=100,
    )
    real = AIService(cfg, ai.redis, db)
    real.provider.generate = AsyncMock()
    with pytest.raises(Unavailable):
        await real.call(123, Feedback, "", {})
    real.provider.generate.assert_not_awaited()
    ai.cfg.ai_enabled = False
    with pytest.raises(Unavailable):
        await ai.call(123, Feedback, "", {})
    for clock, zone in [("25:10", "UTC"), ("12:30", "not/valid")]:
        with pytest.raises(ValueError):
            async with db.begin() as s:
                await configure(s, users[0], {"ZH": [6, None]}, clock, zone)


async def test_manual_vocabulary_and_speech(lab):
    from types import SimpleNamespace

    from app.database.study import AudioCache
    from app.services.tts import TTSService
    from app.services.vocabulary import Meaning, add_manual, personal_words, save_word

    db, ai, (u, v) = lab
    service = TTSService(ai)
    service.provider.speak = AsyncMock(return_value=b"ID3" + bytes(500))
    fid = uuid4().hex
    send = AsyncMock(return_value=SimpleNamespace(voice=SimpleNamespace(file_id=fid)))
    async with db() as s:
        with pytest.raises(ValueError):
            await add_manual(s, u, "z" * 121, ai)
        zh = await add_manual(s, u, "你好", ai)
        assert zh.pinyin == "nǐ hǎo" and zh.language == "ZH"
        await ai.redis.delete(f"verve:ai:rate:{u.telegram_id}")
        word = await add_manual(s, u, "Garden", ai)
        async with s.begin():
            duplicate = await save_word(
                s,
                u.id,
                "EN",
                "  GARDEN  ",
                "manual",
                Meaning(translation="сад", example="A garden."),
            )
            assert duplicate.id == word.id
            other = await save_word(
                s,
                u.id,
                "EN",
                "garden",
                "manual",
                Meaning(translation="огород", example="A vegetable garden."),
            )
            assert other.id != word.id
            for i in range(7):
                await save_word(s, u.id, "EN", f"example{i}", "manual")
            review = await personal_words(s, u.id, "EN")
            assert 3 <= len(review) <= 5 and "example6" in review
        async with db() as foreign:
            with pytest.raises(ValueError):
                await service.deliver(foreign, v, send, wid=word.id)
        await service.deliver(s, u, send, wid=word.id)
        await service.deliver(s, u, send, wid=word.id)
        assert send.await_args.args[0] == fid
        service.provider.speak.assert_awaited_once()
        with pytest.raises(Unavailable):
            await service.deliver(s, u, send, wid=zh.id)
        async with s.begin():
            await s.execute(delete(AudioCache).where(AudioCache.file_id == fid))


async def test_listening_and_article_same_day(lab):
    from types import SimpleNamespace

    from app.database.study import AudioCache
    from app.services.digests import navigator
    from app.services.tts import TTSService

    db, ai, (u, v) = lab
    day = today(u)
    service = TTSService(ai)
    fid = uuid4().hex
    send = AsyncMock(return_value=SimpleNamespace(voice=SimpleNamespace(file_id=fid)))
    async with db() as s:
        async with s.begin():
            await configure(s, u, {"DE": [3, None]}, "09:00", "UTC")
        with pytest.raises(ValueError):
            await open_article(s, u, "DE", day, ai, audio=True)
        async with s.begin():
            await grant(s, u, "trial", f"trial:{u.id}")
            await configure(s, u, {"DE": [3, [1, 2, 3]]}, "09:00", "UTC")
        task, body = await open_article(s, u, "DE", day, ai, audio=True)
        assert "грамматика" in body
        service.provider.speak = AsyncMock(side_effect=TimeoutError)
        with pytest.raises(Unavailable):
            await service.deliver(s, u, send, task=task)
        send.assert_not_awaited()
        await ai.redis.delete(f"verve:tts:rate:{u.telegram_id}")
        service.provider.speak = AsyncMock(return_value=b"ID3" + bytes(200))
        again, _ = await open_article(s, u, "DE", day, ai, audio=True)
        assert task.id == again.id
        for _ in range(2):
            await service.deliver(s, u, send, task=task)
        service.provider.speak.assert_awaited_once()
        assert task.audio_id == fid
        async with s.begin():
            assert len((await s.scalars(select(Word).filter_by(user_id=u.id))).all()) == 5
            s.add(Binding(chat=u.telegram_id, message=777, task=task.id))
        await ai.redis.delete(f"verve:ai:rate:{u.telegram_id}")
        ai.provider.generate = AsyncMock(wraps=ai.provider.generate)
        article, _ = await open_article(s, u, "DE", day, ai)
        assert article.id != task.id
        import json

        payload = ai.provider.generate.await_args.args[0]
        assert len(json.loads(payload["messages"][1]["content"])["review"]) == 5
        await ai.redis.delete(f"verve:ai:rate:{u.telegram_id}")
        assert await answer(s, u, u.telegram_id, 777, "Die Vögel singen.", ai)
        async with s.begin():
            row = (await navigator(s, u)).inline_keyboard[0]
            assert "✅" in row[1].text and "✅" not in row[0].text
            await s.execute(delete(AudioCache).where(AudioCache.file_id == fid))


async def test_tts_controls(lab):
    from app.services.tts import TTSService

    db, ai, (u, v) = lab
    uid = u.telegram_id
    service = TTSService(ai)
    service.provider.speak = AsyncMock(return_value=b"ID3" + bytes(200))
    await ai.redis.set("verve:tts:off", 1, ex=5)
    try:
        with pytest.raises(Unavailable):
            await service.generate(uid, "hello", "en-us", "demo")
    finally:
        await ai.redis.delete("verve:tts:off", f"verve:tts:rate:{uid}")
    service.demo = False
    with pytest.raises(Unavailable):
        service.options("EN")
    ai.cfg.tts_price_per_million = 1000000
    ai.cfg.ai_daily_budget = 4
    with pytest.raises(Unavailable):
        await service.generate(uid, "hello", "voice", "test")
    service.provider.speak.assert_not_awaited()
    ai.cfg.ai_daily_budget = 5
    await service.generate(v.telegram_id, "hello", "voice", "test")
    async with db() as s:
        usage = await s.scalar(select(Usage).filter_by(feature="tts").order_by(Usage.id.desc()))
        assert usage.characters == usage.cost == 5 and usage.status == "received"


async def test_concurrent_pronunciation(lab):
    from types import SimpleNamespace

    from app.database.study import AudioCache
    from app.services.tts import TTSService
    from app.services.vocabulary import save_word

    db, ai, users = lab
    service = TTSService(ai)
    fid = uuid4().hex
    async with db.begin() as s:
        words = [await save_word(s, u.id, "EN", fid + "a", "manual") for u in users]

    async def speak(text, voice):
        await asyncio.sleep(0.2)
        return b"ID3" + bytes(256)

    service.provider.speak = AsyncMock(side_effect=speak)
    send = AsyncMock(return_value=SimpleNamespace(voice=SimpleNamespace(file_id=fid)))

    async def deliver(user, word):
        async with db() as s:
            await service.deliver(s, user, send, wid=word.id)

    await asyncio.gather(*(deliver(u, w) for u, w in zip(users, words, strict=True)))
    assert send.await_count == 2 and send.await_args.args[0] == fid
    service.provider.speak.assert_awaited_once()
    async with db.begin() as s:
        await s.execute(delete(AudioCache).where(AudioCache.file_id == fid))


@pytest.mark.parametrize("lang", ["EN", "DE", "FR", "ES", "ZH"])
async def test_listening_samples(lang):
    import json

    from app.services.ai import MockAIProvider
    from app.services.vocabulary import Listening

    raw, *_ = await MockAIProvider().generate(
        dict(
            response_format=dict(json_schema=dict(name="Listening")),
            messages=[{}, dict(content=json.dumps(dict(language=lang)))],
        )
    )
    lesson = Listening.model_validate_json(raw)
    validate_article(lesson, lang)
    assert len(lesson.words) == len(lesson.glossary) == 5
