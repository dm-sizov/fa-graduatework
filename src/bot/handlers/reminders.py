from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from application.dialog import (
    DialogReply,
    clear_dialog_state,
    get_patient_plan_text,
    handle_reminder_callback_reply,
    handle_skip_followup_callback,
    handle_skip_reason_callback,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.callbacks import (
    ReminderCallback,
    SkipFollowupCallback,
    SkipReasonCallback,
    parse_callback,
)
from bot.handlers._common import CallbackPrefixFilter, reply_with_dialog, require_active_patient
from bot.middlewares import ActorContext
from domain.errors import ValidationError
from i18n import t
from infrastructure.clock import Clock
from infrastructure.config import Settings


def _parse_reminder_callback(raw: str | None) -> ReminderCallback | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed if isinstance(parsed, ReminderCallback) else None


def _parse_skip_reason_callback(raw: str | None) -> SkipReasonCallback | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed if isinstance(parsed, SkipReasonCallback) else None


def _parse_skip_followup_callback(raw: str | None) -> SkipFollowupCallback | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed if isinstance(parsed, SkipFollowupCallback) else None


async def cmd_plan(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    text = await get_patient_plan_text(uow_factory, clock, patient_id=patient_id)
    await message.answer(text)


async def cb_reminder_action(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
    settings: Settings,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _parse_reminder_callback(callback.data)
    if patient_id is None or parsed is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await handle_reminder_callback_reply(
            uow_factory,
            clock,
            patient_id=patient_id,
            occurrence_id=parsed.occurrence_id,
            action=parsed.action,
            base_url=settings.app_base_url,
            dispatcher=dispatcher,
        )
    await reply_with_dialog(callback, reply)


async def cb_skip_reason(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _parse_skip_reason_callback(callback.data)
    if patient_id is None or parsed is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await handle_skip_reason_callback(
            uow_factory,
            clock,
            patient_id=patient_id,
            occurrence_id=parsed.occurrence_id,
            reason=parsed.reason,
        )
    await reply_with_dialog(callback, reply)


async def cb_skip_followup(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _parse_skip_followup_callback(callback.data)
    if patient_id is None or parsed is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await handle_skip_followup_callback(
            uow_factory,
            clock,
            patient_id=patient_id,
            occurrence_id=parsed.occurrence_id,
            action=parsed.action,
        )
    await reply_with_dialog(callback, reply)


def build_router() -> Router:
    router = Router(name="reminders")
    router.message.register(cmd_plan, Command("plan"))
    router.callback_query.register(cb_reminder_action, CallbackPrefixFilter("r:"))
    router.callback_query.register(cb_skip_reason, CallbackPrefixFilter("sr:"))
    router.callback_query.register(cb_skip_followup, CallbackPrefixFilter("sf:"))
    return router


__all__ = [
    "build_router",
    "cb_reminder_action",
    "cb_skip_followup",
    "cb_skip_reason",
    "cmd_plan",
]
