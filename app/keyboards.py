from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from app.texts import CABINET, CLUB, MATERIALS, STUDY


def main_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=CLUB), KeyboardButton(text=MATERIALS)],
            [KeyboardButton(text=STUDY), KeyboardButton(text=CABINET)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def cabinet_menu(owner, support_url, pro):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🆘 поддержка", url=support_url),
                InlineKeyboardButton(
                    text="💎 моя подписка" if pro else "подключить полную версию",
                    callback_data=f"subscription:{owner}",
                ),
            ]
        ]
    )


def admin_menu(owner):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="число пользователей", callback_data=f"admin:count:{owner}"
                )
            ],
            [InlineKeyboardButton(text="найти по ID", callback_data=f"admin:find:{owner}")],
            [InlineKeyboardButton(text="клубы", callback_data=f"club:manage:0:{owner}")],
        ]
    )
