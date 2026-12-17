from datetime import date, timedelta

from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardButton as Button
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import select

from app.database.models import User, UserSettings
from app.database.study import Digest, Task
from app.services.access import active_languages
from app.services.clubs import LANGUAGES
from app.services.study import pro, today
from app.services.subscriptions import query

FLAGS = dict(EN="🇬🇧", FR="🇫🇷", ES="🇪🇸", DE="🇩🇪", ZH="🇨🇳")


def button(user, label, action):
    return Button(text=label, callback_data=f"s:{user.telegram_id}:{action}")


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def navigator(s, user):
    day = today(user)
    premium = await pro(s, user)
    done = set(
        await s.execute(
            select(Task.language, Task.kind)
            .filter_by(user_id=user.id, day=day, pro=premium)
            .where(Task.feedback.is_not(None))
        )
    )
    rows = []
    for lang in await active_languages(s, user):
        label = f"{FLAGS[lang]} {LANGUAGES[lang]}"
        suffix = f"{lang}:{day}"
        row = [
            button(
                user,
                ("✅ " if (lang, "article") in done else "") + label + ": статья",
                "read:" + suffix,
            )
        ]
        if premium:
            row.append(
                button(
                    user,
                    ("✅ " if (lang, "audio") in done else "")
                    + "🎧 "
                    + LANGUAGES[lang]
                    + ": аудио",
                    "audio:" + suffix,
                )
            )
        rows.append(row)
    if not rows:
        raise ValueError("выбери язык в /settings")
    return keyboard(rows)


async def schedule(sessions):
    async with sessions.begin() as s:
        await query(
            s,
            """WITH due AS (
          SELECT u.id, (now() AT TIME ZONE u.timezone)::date AS day
          FROM users u JOIN user_settings c ON c.user_id=u.id
          JOIN subscriptions sub ON sub.user_id=u.id
          WHERE c.enabled AND (now() AT TIME ZONE u.timezone)::time>=c.notification_time
          AND NOT (c.paused AND sub.plan='PRO' AND sub.status='active'
             AND (sub.expires_at IS NULL OR sub.expires_at>now()))
        ), jobs AS (
          SELECT *, 'digest:'||id||':'||day AS k FROM due
        )
        INSERT INTO notification_jobs(type,payload,scheduled_at,dedupe_key)
        SELECT 'digest',jsonb_build_object('uid',id,'day',day,'delivery_key',k),now(),k
        FROM jobs WHERE NOT EXISTS (SELECT 1 FROM notification_jobs WHERE dedupe_key=k)
        LIMIT 100 ON CONFLICT DO NOTHING""",
        )


async def missed(s, uid, day):
    rows = await s.scalars(
        select(Digest).where(
            Digest.user_id == uid, Digest.day >= day - timedelta(days=5), Digest.day < day
        )
    )
    return sum(1 for r in rows if r.sent and r.pro and not r.opened and not r.pause) == 5


def delivery(sessions, bot):
    async def send(payload):
        uid, day = payload["uid"], date.fromisoformat(payload["day"])
        async with sessions.begin() as s:
            user = await s.get(User, uid)
            cfg = await s.get(UserSettings, uid, with_for_update=True)
            if not user or not cfg.enabled or today(user) != day or await s.get(Digest, (uid, day)):
                return
            premium = await pro(s, user)
            if premium and cfg.paused:
                return
            pause = premium and await missed(s, uid, day)
            if pause:
                cfg.paused = True
                msg = "пять дней без занятий. рассылка на паузе"
                markup = keyboard([[button(user, "▶️ возобновить", "resume")]])
            elif await active_languages(s, user):
                msg = "твои задания на сегодня"
                markup = await navigator(s, user)
            else:
                msg = "выбери язык для занятий в /settings"
                markup = None
            s.add(Digest(user_id=uid, day=day, opened=False, pro=premium, sent=False, pause=pause))
        try:
            await bot.send_message(user.telegram_id, msg, reply_markup=markup)
        except TelegramRetryAfter:
            async with sessions.begin() as s:
                await s.delete(await s.get(Digest, (uid, day)))
                if pause:
                    (await s.get(UserSettings, uid)).paused = False
            raise
        async with sessions.begin() as s:
            (await s.get(Digest, (uid, day))).sent = True

    return send
