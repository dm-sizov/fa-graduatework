from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from application.dialog import (
    DialogReply,
    handle_checkin_callback,
    handle_checkin_text,
    select_checkin_callback,
    start_checkin_flow,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.callbacks import CheckinAnswerCallback, CheckinSelectCallback, parse_callback
from bot.handlers._common import (
    ActiveDialogFlowFilter,
    CallbackPrefixFilter,
    PlainTextFilter,
    reply_with_dialog,
    require_active_patient,
)
from bot.middlewares import ActorContext
from domain.errors import ValidationError
from i18n import t
from infrastructure.clock import Clock
from infrastructure.config import Settings


def _parse_checkin_cb(raw: str | None) -> CheckinAnswerCallback | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed if isinstance(parsed, CheckinAnswerCallback) else None


def _parse_checkin_select_cb(raw: str | None) -> CheckinSelectCallback | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed if isinstance(parsed, CheckinSelectCallback) else None


async def cmd_checkin(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    reply = await start_checkin_flow(uow_factory, clock, patient_id=patient_id, mode="checkin")
    await reply_with_dialog(message, reply)


async def cmd_visit(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    reply = await start_checkin_flow(uow_factory, clock, patient_id=patient_id, mode="visit")
    await reply_with_dialog(message, reply)


async def cb_checkin_select(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _parse_checkin_select_cb(callback.data)
    if patient_id is None or parsed is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await select_checkin_callback(
            uow_factory, clock, patient_id=patient_id, checkin_idx=parsed.checkin_idx
        )
    await reply_with_dialog(callback, reply)


async def cb_checkin_answer(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
    settings: Settings,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _parse_checkin_cb(callback.data)
    if patient_id is None or parsed is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await handle_checkin_callback(
            uow_factory,
            clock,
            patient_id=patient_id,
            question_idx=parsed.question_idx,
            option_idx=parsed.option_idx,
            base_url=settings.app_base_url,
            dispatcher=dispatcher,
        )
    await reply_with_dialog(callback, reply)


async def msg_checkin_text(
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
    reply = await handle_checkin_text(
        uow_factory,
        clock,
        patient_id=patient_id,
        text=message.text or "",
        base_url=settings.app_base_url,
        dispatcher=dispatcher,
    )
    await reply_with_dialog(message, reply)


def build_router() -> Router:
    router = Router(name="checkin")
    router.message.register(cmd_checkin, Command("checkin"))
    router.message.register(cmd_visit, Command("visit"))
    router.callback_query.register(cb_checkin_select, CallbackPrefixFilter("cs:"))
    router.callback_query.register(cb_checkin_answer, CallbackPrefixFilter("q:"))
    router.message.register(
        msg_checkin_text, PlainTextFilter(), ActiveDialogFlowFilter(("checkin", "visit"))
    )
    return router


__all__ = [
    "build_router",
    "cb_checkin_answer",
    "cb_checkin_select",
    "cmd_checkin",
    "cmd_visit",
    "msg_checkin_text",
]
