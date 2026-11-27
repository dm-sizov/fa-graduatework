from __future__ import annotations

from aiogram import Router
from aiogram.types import Message

from application.dialog import handle_custom_quiet_hours_text
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.handlers._common import (
    ActiveDialogFlowFilter,
    PlainTextFilter,
    reply_with_dialog,
    require_active_patient,
)
from bot.middlewares import ActorContext
from i18n import t
from infrastructure.clock import Clock


async def msg_settings_quiet_hours(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    reply = await handle_custom_quiet_hours_text(
        uow_factory,
        clock,
        patient_id=patient_id,
        text=message.text or "",
        dispatcher=dispatcher,
    )
    await reply_with_dialog(message, reply)


def build_router() -> Router:
    """Создаёт роутер текстового ввода настроек (строго после red_flag_guard)."""
    router = Router(name="settings_text")
    router.message.register(
        msg_settings_quiet_hours,
        PlainTextFilter(),
        ActiveDialogFlowFilter(("settings_qh",)),
    )
    return router


__all__ = ["build_router", "msg_settings_quiet_hours"]
