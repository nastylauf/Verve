from datetime import date

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton as Button

from app.database.models import UserSettings
from app.database.study import Binding, Digest, Preferences
from app.services.ai import Unavailable
from app.services.clubs import LANGUAGES
from app.services.digests import FLAGS, button, keyboard, navigator
from app.services.study import (
    TOPICS,
    access,
    answer,
    configure,
    levels,
    open_article,
    owned,
    pro,
    resume,
    today,
)
from app.services.timezones import REGIONS, city, find_cities, local_label, parse_schedule, zones
from app.services.tts import TTSService
from app.services.vocabulary import add_manual, get_word, word_page
from app.texts import CABINET, CLUB, MATERIALS, STUDY

router = Router()


class Study(StatesGroup):
    word = State()
    wizard = State()
    clock = State()
    reply = State()


def menu(u, premium):
    return keyboard(
        [
            [button(u, "🧠 вокабуляр", "vocab"), button(u, "📐 грамматика", "later")],
            [
                button(u, "⚙️ настроить рассылку", "setup"),
                Button(
                    text="💎 моя подписка" if premium else "купить подписку",
                    callback_data=f"subscription:{u.telegram_id}",
                ),
            ],
        ]
    )


async def show_day(m, s, u):
    async with s.begin():
        markup = await navigator(s, u)
    await m.answer("твои задания на сегодня", reply_markup=markup)


@router.message(Command("study", "settings"))
@router.message(F.text == STUDY)
async def home(message, session, profile, state):
    if not profile:
        return await message.answer("сначала отправь /start")
    await state.clear()
    async with session.begin():
        cfg = await session.get(UserSettings, profile.id)
        premium = await pro(session, profile)
        digest = await session.get(Digest, (profile.id, today(profile)))
    if not premium and not cfg.enabled:
        return await message.answer(
            "настройки занятий\n🆓 бесплатный тариф — один язык и общая статья каждый день."
            "\n💎 полный тариф — до двух языков и персональные статьи по интересам.",
            reply_markup=keyboard(
                [
                    [
                        button(profile, "🆓 бесплатный тариф", "setup"),
                        Button(
                            text="💎 полный тариф",
                            callback_data=f"subscription:{profile.telegram_id}",
                        ),
                    ]
                ]
            ),
        )
    if premium and cfg.paused:
        return await message.answer(
            "занятия на паузе",
            reply_markup=keyboard([[button(profile, "▶️ возобновить", "resume")]]),
        )
    if not cfg.enabled or message.text.startswith("/settings"):
        return await begin(message, state, profile, premium)
    await message.answer("меню занятий", reply_markup=menu(profile, premium))
    if digest and digest.sent:
        try:
            await show_day(message, session, profile)
        except ValueError as e:
            await message.answer(str(e))


async def begin(m, state, u, premium):
    await state.clear()
    await state.set_state(Study.wizard)
    await state.set_data(dict(premium=premium, choices={}, step="language"))
    await languages(m, u, {})


async def languages(m, u, choices):
    rows = [
        [button(u, FLAGS[k] + " " + v, "language:" + k)]
        for k, v in LANGUAGES.items()
        if k not in choices
    ]
    if choices:
        rows.append([button(u, "оставить один язык", "finish")])
    await m.answer("выбери второй язык" if choices else "выбери язык", reply_markup=keyboard(rows))


async def topics(m, state, u, page, selected):
    await state.update_data(step="topics", selected=selected, page=page)
    rows = [[button(u, "🎲 микс: мне интересно всё", "mix")]]
    items = [
        button(u, ("✅ " if i in selected else "") + TOPICS[i], f"topic:{i}")
        for i in range(page * 12, min(25, page * 12 + 12))
    ]
    rows.extend(items[i : i + 2] for i in range(0, len(items), 2))
    rows.append([button(u, f"{p + 1}/3", f"page:{p}") for p in range(3)])
    rows.append([button(u, "готово", "done")])
    await m("выбери 3–5 тем или микс", reply_markup=keyboard(rows))


async def wizard(m, s, state, u, action, args):
    d = await state.get_data()
    if await state.get_state() != Study.wizard.state:
        raise ValueError("начни настройку заново в /settings")
    choices = d["choices"]
    step = d["step"]
    arg = args[0] if len(args) == 1 else ""
    if step == "language" and action == "language" and arg in LANGUAGES and arg not in choices:
        await state.update_data(step="level", lang=arg)
        return await m.answer(
            "выбери уровень — " + LANGUAGES[arg],
            reply_markup=keyboard(
                [[button(u, label, f"level:{i}") for i, label in enumerate(levels(arg), 1)]]
            ),
        )
    if step == "level" and action == "level" and arg in list("123456"):
        lang = d["lang"]
        choices[lang] = [int(arg), None]
        await state.update_data(choices=choices)
        if d["premium"]:
            async with s.begin():
                pref = await s.get(Preferences, (u.id, lang))
            return await topics(m.answer, state, u, 0, pref.topics if pref else [])
    elif step == "topics":
        selected = d["selected"]
        if action == "page" and arg == str(d["page"]):
            return
        if action == "page" and arg in ("0", "1", "2"):
            return await topics(m.edit_text, state, u, int(arg), selected)
        if action == "topic" and arg in map(str, range(25)):
            i = int(arg)
            if i in selected:
                selected.remove(i)
            elif len(selected) < 5:
                selected.append(i)
            else:
                raise ValueError("выбери не больше пяти тем")
            return await topics(m.edit_text, state, u, d["page"], selected)
        if action != "mix" and not (action == "done" and 3 <= len(selected) <= 5):
            raise ValueError("выбери 3–5 тем или микс")
        choices[d["lang"]][1] = [] if action == "mix" else selected
        await state.update_data(choices=choices)
        if len(choices) == 1:
            await state.update_data(step="language")
            return await languages(m, u, choices)
    elif not (step == "language" and action == "finish" and choices):
        raise ValueError("эта кнопка устарела")
    await state.set_state(Study.clock)
    await clock_prompt(m.answer, u, u.timezone)


async def clock_prompt(send, user, zone):
    await send(
        f"🕒 местное время сейчас\n{local_label(zone)}\n\n"
        "во сколько присылать задания каждый день?\n"
        "напиши только время, например 09:00. если у тебя другое время, сначала смени город.",
        reply_markup=keyboard([[button(user, "🌍 сменить город", "cities:0")]]),
    )


async def choose_zone(m, state, u, action, args):
    if await state.get_state() != Study.clock.state or len(args) != 1:
        raise ValueError("эта кнопка устарела. открой /settings")
    arg = args[0]
    if action == "cities" and arg in ("0", "1"):
        page = int(arg)
        names = list(REGIONS)
        items = [button(u, local_label(z), "zone:" + z) for z in REGIONS[names[page]]]
        rows = [items[i : i + 2] for i in range(0, len(items), 2)]
        rows.append([button(u, names[1 - page], f"cities:{1 - page}")])
        rows.append([button(u, "↩️ назад", "zone:back")])
        return await m.edit_text(
            "выбери город в своём часовом поясе. рядом указано местное время сейчас.\n\n"
            "если города нет в списке, напиши его по-английски, например Tokyo.",
            reply_markup=keyboard(rows),
        )
    if action == "zone" and (arg == "back" or arg in zones()):
        zone = (await state.get_data()).get("zone", u.timezone) if arg == "back" else arg
        await state.update_data(zone=zone)
        return await clock_prompt(m.edit_text, u, zone)
    raise ValueError("выбери город из списка")


@router.callback_query(F.data.startswith("s:"))
async def click(callback, state, session, profile, ai):
    parts = callback.data.split(":")
    if len(parts) < 3 or not profile or str(callback.from_user.id) != parts[1]:
        return await callback.answer("эта кнопка недоступна", show_alert=True)
    await callback.answer()
    m, u, s = callback.message, profile, session
    action, *args = parts[2:]
    try:
        if action in ("cities", "zone"):
            return await choose_zone(m, state, u, action, args)
        if action == "setup":
            async with s.begin():
                premium = await pro(s, u)
            return await begin(m, state, u, premium)
        if action == "vocab":
            await state.clear()
            async with s.begin():
                lock = "" if await pro(s, u) else "🔒 "
            return await m.answer(
                "🧠 вокабуляр",
                reply_markup=keyboard(
                    [
                        [button(u, "📥 закинуть своё слово", "add")],
                        [button(u, "🗂 flashcards", "words:0")],
                        [button(u, lock + "🎤 активная практика с ии", "later")],
                    ]
                ),
            )
        if action == "add":
            await state.clear()
            await state.set_state(Study.word)
            hint = (
                "\n[демо] попробуй hello, garden, bonjour, hola, hallo, 你好 или 花园"
                if ai.cfg.ai_mock
                else ""
            )
            return await m.answer("пришли слово, идиому или фразу до 120 символов" + hint)
        if (
            action in ("words", "entry", "sound")
            and len(args) == 1
            and args[0].isascii()
            and args[0].isdigit()
            and len(args[0]) <= 18
        ):
            n = int(args[0])
            if action == "sound":
                return await TTSService(ai).deliver(s, u, m.answer_voice, wid=n)
            async with s.begin():
                if action == "entry":
                    word = await get_word(s, u, n)
                else:
                    words = await word_page(s, u, n)
            if action == "entry":
                return await show_word(m, u, word, ai)
            rows = [
                [button(u, f"{w.language} · {w.expression[:45]}", f"entry:{w.id}")]
                for w in words[:8]
            ]
            pages = []
            if n:
                pages.append(button(u, "←", f"words:{n - 1}"))
            if len(words) > 8:
                pages.append(button(u, "→", f"words:{n + 1}"))
            if pages:
                rows.append(pages)
            rows.append([button(u, "📥 закинуть своё слово", "add")])
            return await m.answer(
                "выбери слово" if words else "словарь пока пуст", reply_markup=keyboard(rows)
            )
        if action == "later":
            return await m.answer("этот раздел появится позже")
        if action == "resume":
            async with s.begin():
                await resume(s, u)
            return await show_day(m, s, u)
        if action in ("read", "audio") and len(args) == 2:
            lang, day = args[0], date.fromisoformat(args[1])
            audio = action == "audio"
            voice = None
            if audio:
                async with s.begin():
                    if not await access(s, u, lang, day):
                        raise ValueError("аудио доступно с полным тарифом")
                TTSService(ai).options(lang)
            task, body = await open_article(s, u, lang, day, ai, audio=audio)
            if audio:
                voice = await TTSService(ai).deliver(s, u, m.answer_voice, task=task)
                async with s.begin():
                    s.add(Binding(chat=m.chat.id, message=voice.message_id, task=task.id))
            sent = await m.answer(
                body,
                parse_mode="HTML",
                reply_markup=keyboard([[button(u, "✍️ ответить на задание", "reply")]]),
            )
            async with s.begin():
                s.add(Binding(chat=m.chat.id, message=sent.message_id, task=task.id))
            return
        if action == "reply":
            async with s.begin():
                await owned(s, u, m.chat.id, m.message_id)
            await state.set_state(Study.reply)
            await state.set_data({"target": m.message_id})
            return await m.answer("напиши ответ одним сообщением")
        await wizard(m, s, state, u, action, args)
    except (ValueError, Unavailable) as e:
        await m.answer(
            str(e)
            if not isinstance(e, ValueError) or not args or action not in ("read", "audio")
            else "задание недоступно. открой /study"
        )


text_input = F.text & ~F.text.startswith("/") & ~F.text.in_({STUDY, CLUB, CABINET, MATERIALS})


async def show_word(m, u, w, ai):
    label = "[демо] " if ai.cfg.ai_mock else ""
    term = w.expression + (f" ({w.pinyin})" if w.pinyin else "")
    return await m.answer(
        label
        + term
        + "\n"
        + (w.translation or "слово из ранее сохранённой статьи")
        + "\n"
        + w.example,
        reply_markup=keyboard(
            [
                [button(u, "🔊 произношение", f"sound:{w.id}")],
                [button(u, "🗂 все слова", "words:0"), button(u, "📥 добавить ещё", "add")],
            ]
        ),
    )


@router.message(text_input, F.reply_to_message)
@router.message(Study.reply, text_input)
@router.message(Study.clock, text_input)
@router.message(Study.word, text_input)
async def receive(message, state, profile, session, ai):
    if not profile:
        return
    d = await state.get_data()
    try:
        if message.reply_to_message or "target" in d:
            mid = message.reply_to_message.message_id if message.reply_to_message else d["target"]
            feedback = await answer(session, profile, message.chat.id, mid, message.text, ai)
            if d.get("target") == mid:
                await state.clear()
            await message.answer(feedback)
            return await show_day(message, session, profile)
        if await state.get_state() == Study.word.state:
            word = await add_manual(session, profile, message.text, ai)
            await state.clear()
            return await show_word(message, profile, word, ai)
        value = message.text.strip()
        if value and value[0].isalpha():
            matches = find_cities(value)
            return await message.answer(
                "подтверди местное время",
                reply_markup=keyboard(
                    [[button(profile, local_label(z), "zone:" + z)] for z in matches]
                ),
            )
        clock, zone = parse_schedule(value, d.get("zone", profile.timezone))
        async with session.begin():
            await configure(session, profile, d["choices"], clock, zone)
        await state.clear()
        await message.answer(
            f"настройки сохранены ✅\nкаждый день в {clock} · {city(zone)}",
            reply_markup=menu(profile, d["premium"]),
        )
    except (ValueError, Unavailable) as e:
        await message.answer(str(e))
