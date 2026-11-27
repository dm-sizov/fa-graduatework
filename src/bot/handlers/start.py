from __future__ import annotations

from aiogram import Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

from application.dialog import (
    DialogReply,
    DoctorBindPort,
    clear_dialog_state,
    get_pending_consent_reply,
    handle_consent_action,
    start_doctor_bind,
    start_patient_invite,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.callbacks import ConsentAction, ConsentCallback, parse_callback
from bot.handlers._common import CallbackPrefixFilter, reply_with_dialog
from bot.keyboards import patient_menu_keyboard
from bot.middlewares import ActorContext
from domain.errors import ValidationError
from i18n import t
from infrastructure.clock import Clock


def _parse_consent_action(raw: str | None) -> ConsentAction | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed.action if isinstance(parsed, ConsentCallback) else None


async def _bind_doctor_reply(
    message: Message, doctor_binder: DoctorBindPort | None, raw_token: str
) -> DialogReply:
    if message.chat.type != "private":
        return DialogReply(text=t("doctor_bind_invalid"))
    return await start_doctor_bind(
        doctor_binder=doctor_binder, raw_token=raw_token, telegram_chat_id=message.chat.id
    )


async def _start_without_arg(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    if actor.patient_id is None:
        if actor.doctor_id is not None:
            await message.answer(
                "Профиль врача привязан к этому чату. Сюда поступают уведомления об эскалациях."
            )
            return
        await message.answer(t("onboarding_invalid_invite"))
        return
    if actor.patient_status == "withdrawn":
        await message.answer(t("error_consent_withdrawn"))
        return
    if actor.patient_status == "invited":
        reply = await get_pending_consent_reply(uow_factory, clock, patient_id=actor.patient_id)
        await reply_with_dialog(message, reply)
        return
    await clear_dialog_state(uow_factory, patient_id=actor.patient_id)
    await message.answer(t("help_text"), reply_markup=patient_menu_keyboard())


async def cmd_start(
    message: Message,
    command: CommandObject,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    doctor_binder: DoctorBindPort | None = None,
) -> None:
    arg = (command.args or "").strip()
    if arg.startswith("doc_"):
        await reply_with_dialog(message, await _bind_doctor_reply(message, doctor_binder, arg[4:]))
        return
    if arg and actor.telegram_user_id is not None:
        if message.chat.type != "private":
            await message.answer(t("onboarding_invalid_invite"))
            return
        reply = await start_patient_invite(
            uow_factory, clock, raw_token=arg, telegram_user_id=actor.telegram_user_id
        )
        await reply_with_dialog(message, reply)
        return
    await _start_without_arg(message, actor, uow_factory, clock)


async def cb_consent(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
) -> None:
    action = _parse_consent_action(callback.data)
    if action is None:
        await reply_with_dialog(callback, DialogReply(text=t("error_unauthorized_callback")))
        return
    if actor.patient_id is None:
        await reply_with_dialog(callback, DialogReply(text=t("error_not_registered")))
        return
    reply = await handle_consent_action(
        uow_factory,
        clock,
        patient_id=actor.patient_id,
        patient_status=actor.patient_status,
        action=action,
        dispatcher=dispatcher,
    )
    await reply_with_dialog(callback, reply)


def build_router() -> Router:
    router = Router(name="start")
    router.message.register(cmd_start, CommandStart())
    router.callback_query.register(cb_consent, CallbackPrefixFilter("c:"))
    return router


__all__ = ["build_router", "cb_consent", "cmd_start"]
