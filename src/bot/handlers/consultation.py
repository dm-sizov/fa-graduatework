from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from application.dialog import (
    DialogReply,
    clear_dialog_state,
    get_active_dialog,
    get_faq_entry,
    get_faq_menu,
    handle_consultation_confirm,
    handle_consultation_or_free_text,
    handle_consultation_photo,
    start_ask_flow,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.callbacks import ConsultationConfirmCallback, FaqSelectCallback, parse_callback
from bot.handlers._common import (
    CallbackPrefixFilter,
    PhotoDownloader,
    PhotoMessageFilter,
    PlainTextFilter,
    default_download_photo,
    reply_with_dialog,
    require_active_patient,
)
from bot.middlewares import ActorContext
from domain.errors import ValidationError
from domain.ids import PatientId
from i18n import t
from infrastructure.clock import Clock
from infrastructure.config import Settings
from infrastructure.logging import get_logger
from infrastructure.storage import MAX_ATTACHMENT_BYTES, AttachmentStorage

logger = get_logger(__name__)


def _parse_faq_cb(raw: str | None) -> FaqSelectCallback | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed if isinstance(parsed, FaqSelectCallback) else None


def _parse_confirm_cb(raw: str | None) -> ConsultationConfirmCallback | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed if isinstance(parsed, ConsultationConfirmCallback) else None


async def _download_photo_bytes(
    message: Message,
    actor: ActorContext,
    photo_downloader: PhotoDownloader | None,
) -> bytes | None:
    photo = message.photo[-1] if message.photo else None
    if photo is None or message.bot is None:
        return None
    if photo.file_size is not None and photo.file_size > MAX_ATTACHMENT_BYTES:
        await message.answer(t("consultation_attachment_invalid"))
        return None
    loader = photo_downloader or default_download_photo
    try:
        return await loader(message.bot, photo.file_id)
    except Exception as exc:
        logger.warning(
            "telegram_photo_download_failed",
            patient_pseudo_id=str(actor.patient_pseudo_id),
            error_type=type(exc).__name__,
        )
        await message.answer(t("error_generic"))
        return None


PHOTO_BLOCKED_TEXT: str = (
    "Сначала завершите текущее действие или нажмите /cancel, затем отправьте фото."
)


async def _resolve_photo_context(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    photo_downloader: PhotoDownloader | None,
) -> tuple[PatientId, bytes] | None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return None
    active = await get_active_dialog(uow_factory, clock, patient_id=patient_id)
    if active is not None and active[0] != "consultation":
        await message.answer(PHOTO_BLOCKED_TEXT)
        return None
    data = await _download_photo_bytes(message, actor, photo_downloader)
    return (patient_id, data) if data is not None else None


async def cmd_faq(message: Message, actor: ActorContext, uow_factory: UnitOfWorkFactory) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    await reply_with_dialog(message, await get_faq_menu(uow_factory, patient_id=patient_id))


async def cb_faq_select(
    callback: CallbackQuery, actor: ActorContext, uow_factory: UnitOfWorkFactory
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _parse_faq_cb(callback.data)
    if patient_id is None or parsed is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await get_faq_entry(uow_factory, patient_id=patient_id, faq_idx=parsed.faq_idx)
    await reply_with_dialog(callback, reply)


async def cmd_ask(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    reply = await start_ask_flow(uow_factory, clock, patient_id=patient_id)
    await reply_with_dialog(message, reply)


async def cb_consultation_confirm(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
    settings: Settings,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _parse_confirm_cb(callback.data)
    if patient_id is None or parsed is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await handle_consultation_confirm(
            uow_factory,
            clock,
            patient_id=patient_id,
            action=parsed.action,
            base_url=settings.app_base_url,
            dispatcher=dispatcher,
        )
    await reply_with_dialog(callback, reply)


async def msg_photo(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    storage: AttachmentStorage,
    dispatcher: TaskDispatcher,
    settings: Settings,
    photo_downloader: PhotoDownloader | None = None,
) -> None:
    ctx = await _resolve_photo_context(message, actor, uow_factory, clock, photo_downloader)
    if ctx is None:
        return
    reply = await handle_consultation_photo(
        uow_factory,
        clock,
        patient_id=ctx[0],
        data=ctx[1],
        caption=message.caption,
        storage=storage,
        base_url=settings.app_base_url,
        dispatcher=dispatcher,
    )
    await reply_with_dialog(message, reply)


async def msg_unsupported_media(message: Message, actor: ActorContext) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    await message.answer(
        "Поддерживаются только текстовые сообщения и фотографии (JPEG, PNG или WebP до 5 МБ)."
    )


async def msg_free_text(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
    settings: Settings,
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    reply = await handle_consultation_or_free_text(
        uow_factory,
        clock,
        patient_id=patient_id,
        text=message.text or "",
        base_url=settings.app_base_url,
        dispatcher=dispatcher,
    )
    await reply_with_dialog(message, reply)


def build_router() -> Router:
    router = Router(name="consultation")
    router.message.register(cmd_faq, Command("faq"))
    router.message.register(cmd_ask, Command("ask"))
    router.callback_query.register(cb_faq_select, CallbackPrefixFilter("f:"))
    router.callback_query.register(cb_consultation_confirm, CallbackPrefixFilter("k:"))
    router.message.register(msg_photo, PhotoMessageFilter())
    router.message.register(
        msg_unsupported_media,
        F.document | F.voice | F.video | F.sticker | F.audio | F.video_note,
    )
    router.message.register(msg_free_text, PlainTextFilter())
    return router


__all__ = [
    "build_router",
    "cb_consultation_confirm",
    "cb_faq_select",
    "cmd_ask",
    "cmd_faq",
    "msg_free_text",
    "msg_photo",
]
