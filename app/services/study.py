import re
from contextlib import suppress
from datetime import UTC, datetime, time, timedelta
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.database.models import User, UserLanguage, UserSettings
from app.database.study import (
    Analytics,
    Binding,
    Completion,
    Content,
    Digest,
    Preferences,
    Task,
)
from app.services.access import active_languages
from app.services.ai import BUSY, OFF, Article, Feedback, Unavailable
from app.services.clubs import LANGUAGES
from app.services.subscriptions import locked_subscription
from app.services.users import current_subscription
from app.services.vocabulary import Lesson, Listening, personal_words, save_lesson, validate_chinese

TOPICS = """🧠 психология и отношения
✈️ путешествия и эмиграция
🏙 городская жизнь и урбанистика
👗 мода и стиль
🍳 еда и гастрономия
🌿 экология и осознанность
🎬 кино и сериалы
🎵 музыка и индустрия
📚 книги и сторителлинг
🎨 искусство и дизайн
📱 соцсети и интернет-культура
🎮 видеоигры и гик-культура
⛩ аниме и манга
💻 технологии и ИИ
💼 карьера и продуктивность
📈 бизнес и стартапы
💰 личные финансы
🧬 наука и космос
🏃 спорт и биохакинг
🕵️ тру-крайм и тайны
🏛 история и мифы
⚖️ общество и права
🐶 животные и природа
🔮 астрология и самопознание
🎭 юмор и стендап""".splitlines()


def levels(lang):
    return [f"hsk {i}" for i in range(1, 7)] if lang == "ZH" else "a1 a2 b1 b2 c1 c2".split()


def today(user, now=None):
    return (now or datetime.now(UTC)).astimezone(ZoneInfo(user.timezone)).date()


async def pro(s, user):
    return (await current_subscription(s, user))[0] == "PRO"


async def configure(s, user, choices, clock, zone, now=None):
    now = now or datetime.now(UTC)
    try:
        if len(zone) > 64 or not re.fullmatch(r"[a-zA-Z0-9_+./-]+", zone):
            raise ValueError
        ZoneInfo(zone)
        if not await s.scalar(
            text("SELECT 1 FROM pg_timezone_names WHERE name=:name"), {"name": zone}
        ):
            raise ValueError
        if not re.fullmatch(r"\d\d:\d\d", clock):
            raise ValueError
        hour = time.fromisoformat(clock)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("проверь время и город. пример времени — 09:00") from None
    await locked_subscription(s, user.id)
    premium = await pro(s, user)
    cfg = await s.get(UserSettings, user.id, with_for_update=True, populate_existing=True)
    user = await s.get(User, user.id, populate_existing=True)
    rows = {
        r.language: r
        for r in await s.scalars(select(UserLanguage).where(UserLanguage.user_id == user.id))
    }
    old = {lang for lang, r in rows.items() if r.active}
    limit = 2 if premium else 1
    if not 1 <= len(choices) <= limit:
        raise ValueError("проверь количество языков для своего тарифа")
    if old != set(choices):
        if (
            old
            and len(old) <= limit
            and cfg.language_change
            and today(user, cfg.language_change) >= today(user, now)
        ):
            raise ValueError("языки можно менять раз в сутки")
        cfg.language_change = now
    for lang, row in rows.items():
        row.active = lang in choices
    for lang, (level, topics) in choices.items():
        if lang not in LANGUAGES or level not in range(1, 7):
            raise ValueError("проверь язык и уровень")
        if lang not in rows:
            s.add(UserLanguage(user_id=user.id, language=lang, level=level, active=True))
        else:
            rows[lang].level = level
        if premium != (topics is not None):
            raise ValueError("тариф изменился. открой /study")
        if premium:
            if topics and (
                not 3 <= len(set(topics)) == len(topics) <= 5 or not set(topics) <= set(range(25))
            ):
                raise ValueError("выбери 3–5 тем")
            pref = await s.get(Preferences, (user.id, lang))
            if not pref:
                s.add(
                    Preferences(user_id=user.id, language=lang, topics=sorted(topics), changed=now)
                )
            elif pref.topics != sorted(topics):
                if now - pref.changed < timedelta(days=7):
                    raise ValueError("темы можно менять раз в 7 дней")
                pref.changed, pref.topics = now, sorted(topics)
    cfg.enabled, cfg.notification_time, user.timezone = True, hour, zone


async def resume(s, user):
    cfg = await s.get(UserSettings, user.id, with_for_update=True)
    if not cfg.paused or not await pro(s, user):
        raise ValueError("пауза не активна")
    cfg.paused = False


async def access(s, user, lang, day):
    premium = await pro(s, user)
    cfg = await s.get(UserSettings, user.id)
    if today(user) != day or lang not in await active_languages(s, user) or not cfg.enabled:
        raise ValueError("задание недоступно. открой /study")
    if premium and cfg.paused:
        raise ValueError("занятия на паузе. открой /study")
    return premium


PROMPT = """Write an original educational article (~3 minutes, 2200-3000 characters maximum)
and comprehension questions in the requested language at the given level. Use the supplied
interests, or a varied general topic if empty. Include 5-8 distinct i+1 words or idioms one
level higher (rare advanced idioms for C2/HSK6). Return those exact substrings in words.
Plain text without markdown. In Chinese follow EVERY Han span with parenthesized tone-marked
pinyin, including questions and words. No news lookup."""
REVIEW = """Give short friendly feedback in Russian on the student's answer to the article
questions. Praise first. Only genuine grammatical errors with exact quotes and corrections.
Never count missing apostrophes, lowercase i, minor typos or casual contractions like wanna,
gonna, imma as errors. Gently show standard spelling and register. List repetitions and filler
words, and successful phrases from the answer. Add tone-marked pinyin to Chinese."""


def validate_article(article, lang):
    if lang == "ZH":
        for part in [article.text, *article.questions, *article.words]:
            validate_chinese(part)
        if isinstance(article, Lesson):
            for entry in article.glossary:
                validate_chinese(entry.example)


def render(article):
    pattern = "(" + "|".join(map(re.escape, sorted(article.words, key=len, reverse=True))) + ")"
    body = "".join(
        f"<b>{escape(v)}</b>" if i % 2 else escape(v)
        for i, v in enumerate(re.split(pattern, article.text))
    )
    return body + "\n\n" + escape("\n".join(article.questions))


GLOSSARY = """ Provide glossary entries in the exact order of words, each with a concise
Russian translation and a natural example in the target language. Include tone-marked pinyin
after every Chinese span. Naturally weave in the supplied review terms as well."""
AUDIO_PROMPT = """Write a natural spoken monologue for about one minute (100-130 words)
in the target language at the given level using interests if present. In text return the
script only. Explain one colloquial grammar pattern in Russian starting lowercase.
Provide comprehension questions in the target language and 5-8 distinct i+1 words from
the script as exact substrings (rare idioms at C2/HSK6). For Chinese include tone-marked
pinyin in parentheses after every Han span in the script, words and questions."""


def decode(body):
    schema = Listening if "grammar" in body else Lesson if "glossary" in body else Article
    return schema.model_validate(body)


def display(article):
    if not isinstance(article, Listening):
        return render(article)
    lines = [f"{w} — {g.translation}" for w, g in zip(article.words, article.glossary, strict=True)]
    return escape(
        "📝 лексика\n"
        + "\n".join(lines)
        + "\n\n💬 живая грамматика\n"
        + article.grammar
        + "\n\n"
        + "\n".join(article.questions)
    )


async def open_article(s, user, lang, day, ai, *, audio=False):
    kind = "audio" if audio else "article"
    async with s.begin():
        premium = await access(s, user, lang, day)
        if audio and not premium:
            raise ValueError("аудио доступно с полным тарифом")
        digest = await s.get(Digest, (user.id, day))
        if digest:
            digest.opened = True
        level = await s.scalar(select(UserLanguage.level).filter_by(user_id=user.id, language=lang))
        pref = await s.get(Preferences, (user.id, lang)) if premium else None
        interests = [TOPICS[i] for i in pref.topics] if pref else []
        key = f"{'demo' if ai.cfg.ai_mock else 'live'}:{day}:{lang}:" + (
            f"pro:{user.id}" if premium else f"free:{level}"
        )
        if audio:
            key += ":audio"
        existing = await s.scalar(
            select(Task).filter_by(user_id=user.id, day=day, language=lang, pro=premium, kind=kind)
        )
        if existing:
            if existing.content.split(":")[0] != key.split(":")[0]:
                raise ValueError("сменилось окружение. попробуй завтра")
            article = decode((await s.get(Content, existing.content)).body)
            return existing, display(article)
        content = await s.get(Content, key)
        review = await personal_words(s, user.id, lang) if premium and not audio else []
    if not content:
        lock = ai.redis.lock("verve:content:" + key, timeout=155, blocking_timeout=2)
        try:
            acquired = await lock.acquire()
        except RedisError:
            raise Unavailable(OFF) from None
        if not acquired:
            raise Unavailable(BUSY)
        try:
            async with s.begin():
                content = await s.get(Content, key)
            if not content:
                article = await ai.call(
                    user.telegram_id,
                    Listening if audio else Lesson,
                    (AUDIO_PROMPT if audio else PROMPT) + GLOSSARY,
                    dict(
                        language=lang,
                        level=levels(lang)[level - 1],
                        day=str(day),
                        interests=interests,
                        review=review,
                    ),
                )
                validate_article(article, lang)
                async with s.begin():
                    await s.execute(
                        insert(Content)
                        .values(key=key, body=article.model_dump())
                        .on_conflict_do_nothing()
                    )
        finally:
            with suppress(RedisError):
                await lock.release()
    async with s.begin():
        await locked_subscription(s, user.id)
        if premium != await access(s, user, lang, day):
            raise ValueError("тариф изменился")
        await s.execute(
            insert(Task)
            .values(user_id=user.id, day=day, language=lang, pro=premium, content=key, kind=kind)
            .on_conflict_do_nothing()
        )
        task = await s.scalar(
            select(Task).filter_by(user_id=user.id, day=day, language=lang, pro=premium, kind=kind)
        )
        if task.content.split(":")[0] != key.split(":")[0]:
            raise ValueError("сменилось окружение. попробуй завтра")
        article = decode((await s.get(Content, task.content)).body)
        if not audio:
            await save_lesson(s, task, article)
        return task, display(article)


async def owned(s, user, chat, message):
    binding = await s.get(Binding, (chat, message))
    task = await s.get(Task, binding.task) if binding else None
    if (
        not task
        or chat != user.telegram_id
        or task.user_id != user.id
        or (await access(s, user, task.language, task.day)) != task.pro
    ):
        raise ValueError("задание недоступно")
    return task


def genuine(error, answer):
    def norm(v):
        return re.sub(r"['’\s]", "", v.lower())

    a, b = norm(error.original), norm(error.correction)
    return (
        error.original in answer
        and a != b
        and not re.search(r"\b(wanna|gonna|imma)\b", error.original, re.I)
    )


async def answer(s, user, chat, message, value, ai):
    if not 1 <= len(value.strip()) <= 1500:
        raise ValueError("пришли ответ от 1 до 1500 символов")
    async with s.begin():
        task = await owned(s, user, chat, message)
        if task.content.startswith("demo:") != ai.cfg.ai_mock:
            raise ValueError("сменилось окружение. попробуй завтра")
        if task.feedback:
            return task.feedback
        content = await s.get(Content, task.content)
    review = await ai.call(
        user.telegram_id,
        Feedback,
        REVIEW,
        dict(
            article={k: content.body[k] for k in ("text", "questions")},
            answer=value,
            language=task.language,
        ),
    )
    async with s.begin():
        await locked_subscription(s, user.id)
        task = await owned(s, user, chat, message)
        await s.refresh(task, with_for_update=True)
        if not task.feedback:
            task.feedback = review.feedback
            s.add(
                Analytics(
                    task=task.id,
                    data=dict(
                        errors=[
                            dict(**e.model_dump(), status="unresolved")
                            for e in review.errors
                            if genuine(e, value)
                        ],
                        repetitions=review.repetitions,
                        good=review.good,
                    ),
                )
            )
            s.add(Completion(task=task.id, completed=datetime.now(UTC)))
        return task.feedback
