from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from application.dialog import (
    DialogReply,
    clear_dialog_state,
    get_faq_menu,
    get_patient_plan_text,
    get_patient_progress_text,
    get_settings_reply,
    start_ask_flow,
    start_checkin_flow,
    start_metrics_flow,
)
from application.uow import UnitOfWorkFactory
from bot.handlers._common import (
    CancelTextFilter,
    MenuButtonFilter,
    reply_with_dialog,
    require_active_patient,
    require_registered_patient,
)
from bot.keyboards import (
    MENU_BTN_ASK,
    MENU_BTN_CHECKIN,
    MENU_BTN_FAQ,
    MENU_BTN_METRICS,
    MENU_BTN_PLAN,
    MENU_BTN_PROGRESS,
)
from bot.middlewares import ActorContext
from domain.ids import PatientId
from i18n import t
from infrastructure.clock import Clock


async def _dispatch_menu_action(
    label: str,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    patient_id: PatientId,
) -> DialogReply:
    if label == MENU_BTN_PLAN:
        return DialogReply(
            text=await get_patient_plan_text(uow_factory, clock, patient_id=patient_id)
        )
    if label == MENU_BTN_CHECKIN:
        return await start_checkin_flow(uow_factory, clock, patient_id=patient_id, mode="checkin")
    if label == MENU_BTN_METRICS:
        return await start_metrics_flow(uow_factory, patient_id=patient_id)
    if label == MENU_BTN_PROGRESS:
        return DialogReply(
            text=await get_patient_progress_text(uow_factory, clock, patient_id=patient_id)
        )
    if label == MENU_BTN_FAQ:
        return await get_faq_menu(uow_factory, patient_id=patient_id)
    if label == MENU_BTN_ASK:
        return await start_ask_flow(uow_factory, clock, patient_id=patient_id)
    return await get_settings_reply(uow_factory, patient_id=patient_id)


async def cmd_cancel(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
) -> None:
    patient_id, err = require_registered_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    await message.answer(t("action_cancelled"))


async def cmd_progress(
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
    text = await get_patient_progress_text(uow_factory, clock, patient_id=patient_id)
    await message.answer(text)


async def msg_menu_button(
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
    label = (message.text or "").strip()
    reply = await _dispatch_menu_action(label, uow_factory, clock, patient_id)
    await reply_with_dialog(message, reply)


def build_router() -> Router:
    """Создаёт роутер меню, /progress и отмены действий (строго после red_flag_guard)."""
    router = Router(name="menu")
    router.message.register(cmd_cancel, Command("cancel"))
    router.message.register(cmd_cancel, CancelTextFilter())
    router.message.register(cmd_progress, Command("progress"))
    router.message.register(msg_menu_button, MenuButtonFilter())
    return router


__all__ = ["build_router", "cmd_cancel", "cmd_progress", "msg_menu_button"]
