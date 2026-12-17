from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton as Button
from aiogram.types import InlineKeyboardMarkup
from aiohttp import ClientError
from sqlalchemy import func, select

from app.database.clubs import ClubSlot
from app.database.models import AdminLog
from app.payments import checkout
from app.services.clubs import LANGUAGES, available, change_slot, waitlist
from app.services.workbook import PROMPTS, parse_date, parse_step
from app.texts import CLUB

router = Router()


class Editor(StatesGroup):
    creating = State()
    moving = State()


def menu(owner, actions):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [Button(text=label, callback_data=f"club:{action}:{key}:{owner}")]
            for label, action, key in actions
        ]
    )


def date_label(slot):
    local = slot.starts_at.astimezone(ZoneInfo(slot.timezone))
    return f"{local:%d.%m.%Y %H:%M} {slot.timezone}"


def caption(slot):
    return (
        f"{slot.topic}\n{slot.description}\n{date_label(slot)}\n"
        f"{LANGUAGES[slot.language]} · {slot.levels} · {slot.price / 100:.2f} ₽"
    )


@router.message(Command("club"))
@router.message(F.text == CLUB)
async def clubs(message, state):
    await state.clear()
    await message.answer(
        "разговорные клубы · выбери язык",
        reply_markup=menu(
            message.from_user.id, [(label, "list", code) for code, label in LANGUAGES.items()]
        ),
    )


async def show_slots(message, session, owner, language):
    async with session.begin():
        slots = await available(session, language)
    if not slots:
        await message.answer(
            "на ближайшие семь дней встреч пока нет",
            reply_markup=menu(owner, [("🔔 записаться в лист ожидания", "wait", language)]),
        )
    for slot in slots:
        await message.answer_photo(
            slot.photo,
            caption=caption(slot),
            reply_markup=menu(
                owner,
                [
                    (
                        f"записаться · {date_label(slot)}",
                        "book",
                        slot.id,
                    )
                ],
            ),
        )


@router.callback_query(F.data.startswith("club:"))
async def action(callback, session, state, settings, profile):
    owner = callback.from_user.id
    parts = callback.data.split(":")
    if len(parts) != 4 or parts[-1] != str(owner):
        await callback.answer("эта кнопка недоступна", show_alert=True)
        return
    _, command, key, _ = parts
    if command in ("list", "wait"):
        valid = key in LANGUAGES
    else:
        valid = key.isascii() and key.isdecimal() and len(key) <= 19 and int(key) < 2**63
    if not valid:
        await callback.answer("эта кнопка недоступна", show_alert=True)
        return
    if command not in ("list", "wait", "book") and owner not in settings.admin_ids:
        await callback.answer("доступ закрыт", show_alert=True)
        return
    if not profile and command in ("book", "wait"):
        await callback.answer("сначала отправь /start", show_alert=True)
        return
    await callback.answer()
    message = callback.message
    try:
        if command == "list" and key in LANGUAGES:
            await show_slots(message, session, owner, key)
        elif command == "wait":
            async with session.begin():
                await waitlist(session, profile.id, key)
            await message.answer(f"ты в листе ожидания · {LANGUAGES[key]}")
        elif command == "book":
            url, until = await checkout(session, settings, int(key), profile.id)
            local = until.astimezone(ZoneInfo(profile.timezone))
            await message.answer(
                f"место за тобой до {local:%H:%M} ({profile.timezone})",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[Button(text="оплатить", url=url)]]
                ),
            )
        elif command == "manage":
            await state.clear()
            async with session.begin():
                slots = (
                    await session.scalars(
                        select(ClubSlot)
                        .where(ClubSlot.status == "published", ClubSlot.starts_at > func.now())
                        .order_by(ClubSlot.starts_at)
                    )
                ).all()
            await message.answer(
                "управление клубами", reply_markup=menu(owner, [("создать встречу", "new", 0)])
            )
            for slot in slots:
                await message.answer(
                    caption(slot),
                    reply_markup=menu(
                        owner,
                        [("перенести", "move", slot.id), ("отменить встречу", "confirm", slot.id)],
                    ),
                )
        elif command == "new":
            await state.clear()
            await state.set_state(Editor.creating)
            await state.update_data(field="language", fields={})
            await message.answer(PROMPTS["language"])
        elif command == "move":
            await state.clear()
            await state.set_state(Editor.moving)
            await state.update_data(slot_id=int(key))
            await message.answer(PROMPTS["starts_at"])
        elif command == "confirm":
            await message.answer(
                "отменить встречу и уведомить участников?",
                reply_markup=menu(owner, [("да, отменить", "cancel", key)]),
            )
        elif command in ("publish", "cancel", "discard"):
            draft = (await state.get_data()).get("draft")
            async with session.begin():
                slot = await session.get(ClubSlot, int(key), with_for_update=True)
                if command == "cancel":
                    await change_slot(session, int(key))
                elif not slot or slot.status != "draft" or draft != slot.id:
                    raise ValueError("предпросмотр устарел")
                elif command == "publish":
                    if slot.starts_at <= await session.scalar(select(func.now())):
                        raise ValueError("дата встречи уже прошла")
                    slot.status = "published"
                else:
                    slot.status = "cancelled"
                session.add(AdminLog(actor=owner, action="club_" + command, target=slot.id))
            await state.clear()
            await message.answer(
                "встреча опубликована" if command == "publish" else "встреча отменена"
            )
    except ValueError as error:
        await message.answer(str(error) if type(error) is ValueError else "проверь выбор встречи")
    except (TimeoutError, ClientError):
        await message.answer("сервис оплаты недоступен. повтори попытку в течение 15 минут")


@router.message(Editor.moving, F.text, ~F.text.startswith("/"))
@router.message(Editor.creating, F.photo | F.document | (F.text & ~F.text.startswith("/")))
async def input_step(message, state, settings, session):
    owner = message.from_user.id
    if owner not in settings.admin_ids:
        await state.clear()
        await message.answer("доступ закрыт")
        return
    data = await state.get_data()
    try:
        if await state.get_state() == Editor.moving.state:
            start, zone = parse_date(message.text or "")
            async with session.begin():
                await change_slot(session, data["slot_id"], start)
                slot = await session.get(ClubSlot, data["slot_id"])
                slot.timezone = zone
                session.add(AdminLog(actor=owner, action="club_move", target=slot.id))
            await state.clear()
            await message.answer("встреча перенесена")
            return
        fields = {
            k: v
            for k, v in data["fields"].items()
            if k in PROMPTS or k in ("timezone", "workbook_kind")
        }
        field = data["field"]
        if field not in PROMPTS:
            # Resume a draft saved before the workbook step was simplified.
            field = data["field"] = "meeting_url"
            await state.update_data(field=field, fields=fields)
        fields.update(parse_step(field, message, fields))
    except ValueError:
        await message.answer(PROMPTS[data.get("field", "starts_at")])
        return
    steps = list(PROMPTS)
    if field != steps[-1]:
        following = steps[steps.index(field) + 1]
        await state.update_data(field=following, fields=fields)
        await message.answer(PROMPTS[following])
        return
    fields["starts_at"] = datetime.fromisoformat(fields["starts_at"])
    slot = ClubSlot(**fields)
    async with session.begin():
        session.add(slot)
        await session.flush()
    await state.clear()
    await state.update_data(draft=slot.id)
    await message.answer_photo(slot.photo, caption=caption(slot))
    await message.answer(
        f"места: {slot.capacity or 'без ограничения'}\n{slot.meeting_url}",
        reply_markup=menu(
            owner, [("опубликовать", "publish", slot.id), ("отменить", "discard", slot.id)]
        ),
    )
