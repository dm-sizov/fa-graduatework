from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from application.ports import InlineButton
from bot.callbacks import MAX_CALLBACK_BYTES, ConsentManageCallback, encode_callback
from domain.errors import ValidationError
from i18n import t

MENU_BTN_PLAN = "План"
MENU_BTN_CHECKIN = "Опрос"
MENU_BTN_METRICS = "Показатели"
MENU_BTN_PROGRESS = "Прогресс"
MENU_BTN_FAQ = "Частые вопросы"
MENU_BTN_ASK = "Написать врачу"
MENU_BTN_SETTINGS = "Настройки"

MENU_BUTTON_TEXTS: frozenset[str] = frozenset(
    {
        MENU_BTN_PLAN,
        MENU_BTN_CHECKIN,
        MENU_BTN_METRICS,
        MENU_BTN_PROGRESS,
        MENU_BTN_FAQ,
        MENU_BTN_ASK,
        MENU_BTN_SETTINGS,
    }
)
CANCEL_TEXT: str = "Отмена"


def build_reply_markup(
    buttons: Sequence[Sequence[InlineButton]],
) -> InlineKeyboardMarkup | None:
    """Строит InlineKeyboardMarkup и проверяет ограничение callback_data <= 64 байт UTF-8."""
    rows: list[list[InlineKeyboardButton]] = []
    for row in buttons:
        built_row: list[InlineKeyboardButton] = []
        for btn in row:
            if (
                btn.callback_data is not None
                and len(btn.callback_data.encode("utf-8")) > MAX_CALLBACK_BYTES
            ):
                raise ValidationError(
                    f"Button callback_data exceeds {MAX_CALLBACK_BYTES} UTF-8 bytes."
                )
            built_row.append(
                InlineKeyboardButton(
                    text=btn.text,
                    callback_data=btn.callback_data,
                    url=btn.url,
                )
            )
        if built_row:
            rows.append(built_row)
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _require_markup(buttons: Sequence[Sequence[InlineButton]]) -> InlineKeyboardMarkup:
    markup = build_reply_markup(buttons)
    if markup is None:
        raise ValidationError("Keyboard must contain at least one button.")
    return markup


def stop_confirm_keyboard() -> InlineKeyboardMarkup:
    return _require_markup(
        (
            (
                InlineButton(
                    text=t("btn_confirm_stop"),
                    callback_data=encode_callback(ConsentManageCallback(action="stop_ok")),
                ),
            ),
            (
                InlineButton(
                    text=t("btn_cancel"),
                    callback_data=encode_callback(ConsentManageCallback(action="cancel")),
                ),
            ),
        )
    )


def delete_step1_keyboard() -> InlineKeyboardMarkup:
    return _require_markup(
        (
            (
                InlineButton(
                    text=t("btn_confirm_delete_step1"),
                    callback_data=encode_callback(ConsentManageCallback(action="del_step2")),
                ),
            ),
            (
                InlineButton(
                    text=t("btn_cancel"),
                    callback_data=encode_callback(ConsentManageCallback(action="cancel")),
                ),
            ),
        )
    )


def patient_menu_keyboard() -> ReplyKeyboardMarkup:
    """Постоянное меню быстрых команд пациента без эмодзи."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text=MENU_BTN_PLAN),
                KeyboardButton(text=MENU_BTN_CHECKIN),
                KeyboardButton(text=MENU_BTN_METRICS),
            ],
            [
                KeyboardButton(text=MENU_BTN_PROGRESS),
                KeyboardButton(text=MENU_BTN_FAQ),
            ],
            [
                KeyboardButton(text=MENU_BTN_ASK),
                KeyboardButton(text=MENU_BTN_SETTINGS),
            ],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def remove_menu_keyboard() -> ReplyKeyboardRemove:
    return ReplyKeyboardRemove(remove_keyboard=True)


__all__ = [
    "CANCEL_TEXT",
    "MENU_BTN_ASK",
    "MENU_BTN_CHECKIN",
    "MENU_BTN_FAQ",
    "MENU_BTN_METRICS",
    "MENU_BTN_PLAN",
    "MENU_BTN_PROGRESS",
    "MENU_BTN_SETTINGS",
    "MENU_BUTTON_TEXTS",
    "build_reply_markup",
    "delete_step1_keyboard",
    "patient_menu_keyboard",
    "remove_menu_keyboard",
    "stop_confirm_keyboard",
]
