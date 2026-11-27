from __future__ import annotations

import io
from collections.abc import Awaitable, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove

from application.dialog import DialogReply, has_active_flow
from application.uow import UnitOfWorkFactory
from bot.keyboards import (
    CANCEL_TEXT,
    MENU_BUTTON_TEXTS,
    build_reply_markup,
    patient_menu_keyboard,
    remove_menu_keyboard,
)
from bot.middlewares import ActorContext
from domain.ids import PatientId
from i18n import t
from infrastructure.clock import Clock

ReplyMarkup = ReplyKeyboardMarkup | ReplyKeyboardRemove | None

PhotoDownloader = Callable[[Bot, str], Awaitable[bytes]]


async def default_download_photo(bot: Bot, file_id: str) -> bytes:
    buf = io.BytesIO()
    await bot.download(file_id, destination=buf, timeout=15)
    return buf.getvalue()


def require_registered_patient(actor: ActorContext) -> tuple[PatientId | None, str | None]:
    """Проверяет привязку пациента вне зависимости от статуса согласия."""
    if actor.patient_id is None:
        return (None, t("error_not_registered"))
    return (actor.patient_id, None)


def require_active_patient(actor: ActorContext) -> tuple[PatientId | None, str | None]:
    """Проверяет статус пациента и возвращает идентификатор или текст отказа."""
    if actor.patient_id is None:
        return (None, t("error_not_registered"))
    if actor.patient_status == "withdrawn":
        return (None, t("error_consent_withdrawn"))
    if actor.patient_status == "invited":
        return (None, t("onboarding_consent_required"))
    return (actor.patient_id, None)


def _resolve_reply_keyboard(reply: DialogReply) -> ReplyMarkup:
    if reply.reply_keyboard == "menu":
        return patient_menu_keyboard()
    if reply.reply_keyboard == "remove":
        return remove_menu_keyboard()
    return None


TELEGRAM_TEXT_LIMIT: int = 4096


def _safe_telegram_text(text: str) -> str:
    if len(text) <= TELEGRAM_TEXT_LIMIT:
        return text
    return f"{text[: TELEGRAM_TEXT_LIMIT - 1]}…"


async def reply_with_dialog(target: Message | CallbackQuery, reply: DialogReply) -> None:
    """Отправляет или редактирует ответ диалогового сервиса и клавиатуру."""
    text = _safe_telegram_text(reply.text)
    inline_markup = build_reply_markup(reply.buttons)
    reply_kb = _resolve_reply_keyboard(reply) if not reply.buttons else None
    markup = reply_kb if reply_kb is not None else inline_markup
    if not isinstance(target, CallbackQuery):
        await target.answer(text, reply_markup=markup)
        return
    if not isinstance(target.message, Message):
        return
    if not reply.edit_message or reply_kb is not None:
        await target.message.answer(text, reply_markup=markup)
        return
    try:
        await target.message.edit_text(text, reply_markup=inline_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            await target.message.answer(text, reply_markup=inline_markup)


class CallbackPrefixFilter(BaseFilter):
    def __init__(self, prefix: str) -> None:
        self._prefix = prefix

    async def __call__(self, event: CallbackQuery) -> bool:
        return isinstance(event.data, str) and event.data.startswith(self._prefix)


class PlainTextFilter(BaseFilter):
    """Фильтр непустых текстовых сообщений без префикса команды и кнопок меню."""

    async def __call__(self, event: Message) -> bool:
        if not isinstance(event.text, str):
            return False
        clean = event.text.strip()
        return (
            bool(clean)
            and not clean.startswith("/")
            and clean not in MENU_BUTTON_TEXTS
            and clean.casefold() != CANCEL_TEXT.casefold()
        )


NonMenuPlainTextFilter = PlainTextFilter


class MenuButtonFilter(BaseFilter):
    async def __call__(self, event: Message) -> bool:
        return isinstance(event.text, str) and event.text.strip() in MENU_BUTTON_TEXTS


class CancelTextFilter(BaseFilter):
    async def __call__(self, event: Message) -> bool:
        return (
            isinstance(event.text, str) and event.text.strip().casefold() == CANCEL_TEXT.casefold()
        )


class PhotoMessageFilter(BaseFilter):
    async def __call__(self, event: Message) -> bool:
        return bool(event.photo)


class ActiveDialogFlowFilter(BaseFilter):
    def __init__(self, flows: tuple[str, ...]) -> None:
        self._flows = flows

    async def __call__(
        self,
        event: Message,
        actor: ActorContext,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
    ) -> bool:
        del event
        return await has_active_flow(
            uow_factory, clock, patient_id=actor.patient_id, flows=self._flows
        )


__all__ = [
    "ActiveDialogFlowFilter",
    "CallbackPrefixFilter",
    "CancelTextFilter",
    "MenuButtonFilter",
    "NonMenuPlainTextFilter",
    "PhotoDownloader",
    "PhotoMessageFilter",
    "PlainTextFilter",
    "default_download_photo",
    "reply_with_dialog",
    "require_active_patient",
    "require_registered_patient",
]
