from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from application.dialog import (
    DialogReply,
    apply_quiet_hours_preset,
    apply_timezone_selection,
    clear_dialog_state,
    get_pause_prompt,
    get_quiet_hours_menu_reply,
    get_settings_reply,
    get_timezone_menu_reply,
    handle_consent_manage_action,
    start_custom_quiet_hours_flow,
    upsert_dialog_state,
)
from application.onboarding import toggle_medication_names
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.callbacks import (
    ConsentManageCallback,
    MedNamesSettingCallback,
    ParsedCallback,
    QuietHoursPresetCallback,
    SettingsMenuCallback,
    TimezoneSelectCallback,
    parse_callback,
)
from bot.handlers._common import (
    CallbackPrefixFilter,
    reply_with_dialog,
    require_active_patient,
    require_registered_patient,
)
from bot.keyboards import delete_step1_keyboard, patient_menu_keyboard, stop_confirm_keyboard
from bot.middlewares import ActorContext
from domain.errors import ValidationError
from domain.ids import PatientId
from i18n import t
from infrastructure.clock import Clock
from infrastructure.storage import AttachmentStorage


def _safe_parse(raw: str | None) -> ParsedCallback | None:
    try:
        return parse_callback(raw or "")
    except ValidationError:
        return None


async def cmd_help(
    message: Message,
    actor: ActorContext | None = None,
    uow_factory: UnitOfWorkFactory | None = None,
) -> None:
    if (
        uow_factory is not None
        and actor is not None
        and actor.patient_id is not None
        and actor.patient_status != "invited"
    ):
        await clear_dialog_state(uow_factory, patient_id=actor.patient_id)
    markup = (
        patient_menu_keyboard()
        if actor is not None and actor.patient_status not in (None, "invited", "withdrawn")
        else None
    )
    await message.answer(t("help_text"), reply_markup=markup)


async def cmd_settings(
    message: Message, actor: ActorContext, uow_factory: UnitOfWorkFactory
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    reply = await get_settings_reply(uow_factory, patient_id=patient_id)
    await reply_with_dialog(message, reply)


async def cb_med_names(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _safe_parse(callback.data)
    if patient_id is None or not isinstance(parsed, MedNamesSettingCallback):
        text = err or t("error_unauthorized_callback")
    else:
        await toggle_medication_names(uow_factory, clock, patient_id=patient_id, show=parsed.show)
        status = "включён" if parsed.show else "выключен"
        text = t("settings_med_names_updated", status=status)
    await reply_with_dialog(callback, DialogReply(text=text))


async def cb_settings_nav(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _safe_parse(callback.data)
    if patient_id is None or not isinstance(parsed, SettingsMenuCallback):
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        await clear_dialog_state(uow_factory, patient_id=patient_id)
        if parsed.section == "qh":
            reply = get_quiet_hours_menu_reply()
        elif parsed.section == "tz":
            reply = get_timezone_menu_reply()
        else:
            reply = await get_settings_reply(uow_factory, patient_id=patient_id, edit_message=True)
    await reply_with_dialog(callback, reply)


async def cb_quiet_preset(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _safe_parse(callback.data)
    if patient_id is None or not isinstance(parsed, QuietHoursPresetCallback):
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    elif parsed.preset == "cust":
        reply = await start_custom_quiet_hours_flow(uow_factory, clock, patient_id=patient_id)
    else:
        reply = await apply_quiet_hours_preset(
            uow_factory, clock, patient_id=patient_id, preset=parsed.preset, dispatcher=dispatcher
        )
    await reply_with_dialog(callback, reply)


async def cb_timezone_select(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _safe_parse(callback.data)
    if patient_id is None or not isinstance(parsed, TimezoneSelectCallback):
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await apply_timezone_selection(
            uow_factory, clock, patient_id=patient_id, tz_idx=parsed.tz_idx, dispatcher=dispatcher
        )
    await reply_with_dialog(callback, reply)


async def cmd_pause(message: Message, actor: ActorContext, uow_factory: UnitOfWorkFactory) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    await reply_with_dialog(message, get_pause_prompt(actor.patient_status))


async def cmd_stop(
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
    await upsert_dialog_state(
        uow_factory, clock, patient_id=patient_id, flow="stop", step="confirm", data={}
    )
    await message.answer(t("stop_prompt"), reply_markup=stop_confirm_keyboard())


def _resolve_manage_cb(
    actor: ActorContext, raw: str | None
) -> tuple[ConsentManageCallback | None, PatientId | None, str | None]:
    parsed = _safe_parse(raw)
    if not isinstance(parsed, ConsentManageCallback):
        return (None, None, None)
    if parsed.action in ("del_step2", "del_ok", "cancel"):
        pid, err = require_registered_patient(actor)
    else:
        pid, err = require_active_patient(actor)
    return (parsed, pid, err)


async def cmd_delete(message: Message, actor: ActorContext, uow_factory: UnitOfWorkFactory) -> None:
    patient_id, err = require_registered_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    await message.answer(t("delete_confirm_step1"), reply_markup=delete_step1_keyboard())


async def cb_consent_manage(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    storage: AttachmentStorage,
    dispatcher: TaskDispatcher,
) -> None:
    consent_cb, patient_id, err = _resolve_manage_cb(actor, callback.data)
    if patient_id is None or consent_cb is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await handle_consent_manage_action(
            uow_factory,
            clock,
            patient_id=patient_id,
            action=consent_cb.action,
            storage=storage,
            dispatcher=dispatcher,
        )
    await reply_with_dialog(callback, reply)


def build_router() -> Router:
    router = Router(name="settings")
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_settings, Command("settings"))
    router.message.register(cmd_pause, Command("pause"))
    router.message.register(cmd_stop, Command("stop"))
    router.message.register(cmd_delete, Command("delete"))
    router.callback_query.register(cb_med_names, CallbackPrefixFilter("s:med:"))
    router.callback_query.register(cb_settings_nav, CallbackPrefixFilter("s:qh"))
    router.callback_query.register(cb_settings_nav, CallbackPrefixFilter("s:tz"))
    router.callback_query.register(cb_settings_nav, CallbackPrefixFilter("s:back"))
    router.callback_query.register(cb_quiet_preset, CallbackPrefixFilter("s:q:"))
    router.callback_query.register(cb_timezone_select, CallbackPrefixFilter("s:t:"))
    router.callback_query.register(cb_consent_manage, CallbackPrefixFilter("p:"))
    return router


__all__ = [
    "build_router",
    "cb_consent_manage",
    "cb_med_names",
    "cb_quiet_preset",
    "cb_settings_nav",
    "cb_timezone_select",
    "cmd_delete",
    "cmd_help",
    "cmd_pause",
    "cmd_settings",
    "cmd_stop",
]
