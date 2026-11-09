from __future__ import annotations

from typing import Literal

from application import onboarding as ob
from application.dialog._onboarding import (
    get_pause_prompt,
    get_pending_consent_reply,
    handle_consent_action,
    handle_consent_manage_action,
    start_doctor_bind,
    start_patient_invite,
)
from application.dialog._progress import get_patient_plan_text, get_patient_progress_text
from application.dialog._reminders import (
    handle_reminder_callback as _handle_reminder_callback,
    handle_reminder_callback_reply as _handle_reminder_callback_reply,
    handle_skip_followup_callback,
    handle_skip_reason_callback,
)
from application.dialog._settings import (
    BOT_TIMEZONES,
    apply_quiet_hours_preset as _apply_quiet_hours_preset,
    apply_timezone_selection as _apply_timezone_selection,
    get_quiet_hours_menu_reply,
    get_settings_reply,
    get_timezone_menu_reply,
    handle_custom_quiet_hours_text as _handle_custom_quiet_hours_text,
    start_custom_quiet_hours_flow,
)
from application.dialog._state import (
    ASK_TTL_MINUTES,
    CONSENT_TTL_MINUTES,
    FLOW_TTL_MINUTES,
    DialogReply,
    DoctorBindPort,
    DoctorBindResult,
    SkipReasonCode,
    clear_dialog_state,
    get_active_dialog,
    has_active_flow,
    upsert_dialog_state,
)
from application.ports import TaskDispatcher
from application.reminders import record_patient_action
from application.reminders.schedule_sync import recalculate_patient_occurrences_in_tx
from application.uow import UnitOfWorkFactory
from domain import ids
from infrastructure.clock import Clock

# Ссылка на модуль onboarding сохранена на уровне фасада для перехвата в тестах.
_OB_MODULE = ob


async def handle_reminder_callback_reply(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    occurrence_id: ids.OccurrenceId,
    action: Literal["taken", "skipped", "snoozed"],
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> DialogReply:
    return await _handle_reminder_callback_reply(
        uow_factory,
        clock,
        patient_id=patient_id,
        occurrence_id=occurrence_id,
        action=action,
        base_url=base_url,
        dispatcher=dispatcher,
        record_action_fn=record_patient_action,
    )


async def handle_reminder_callback(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    occurrence_id: ids.OccurrenceId,
    action: Literal["taken", "skipped", "snoozed"],
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> str:
    return await _handle_reminder_callback(
        uow_factory,
        clock,
        patient_id=patient_id,
        occurrence_id=occurrence_id,
        action=action,
        base_url=base_url,
        dispatcher=dispatcher,
        record_action_fn=record_patient_action,
    )


async def apply_quiet_hours_preset(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    preset: Literal["2208", "2307", "off"],
    dispatcher: TaskDispatcher | None = None,
) -> DialogReply:
    return await _apply_quiet_hours_preset(
        uow_factory,
        clock,
        patient_id=patient_id,
        preset=preset,
        dispatcher=dispatcher,
        recalculate_fn=recalculate_patient_occurrences_in_tx,
    )


async def handle_custom_quiet_hours_text(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    text: str,
    dispatcher: TaskDispatcher | None = None,
) -> DialogReply:
    return await _handle_custom_quiet_hours_text(
        uow_factory,
        clock,
        patient_id=patient_id,
        text=text,
        dispatcher=dispatcher,
        recalculate_fn=recalculate_patient_occurrences_in_tx,
    )


async def apply_timezone_selection(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    tz_idx: int,
    dispatcher: TaskDispatcher | None = None,
) -> DialogReply:
    return await _apply_timezone_selection(
        uow_factory,
        clock,
        patient_id=patient_id,
        tz_idx=tz_idx,
        dispatcher=dispatcher,
        recalculate_fn=recalculate_patient_occurrences_in_tx,
    )


__all__ = [
    "ASK_TTL_MINUTES",
    "BOT_TIMEZONES",
    "CONSENT_TTL_MINUTES",
    "FLOW_TTL_MINUTES",
    "DialogReply",
    "DoctorBindPort",
    "DoctorBindResult",
    "SkipReasonCode",
    "apply_quiet_hours_preset",
    "apply_timezone_selection",
    "clear_dialog_state",
    "get_active_dialog",
    "get_patient_plan_text",
    "get_patient_progress_text",
    "get_pause_prompt",
    "get_pending_consent_reply",
    "get_quiet_hours_menu_reply",
    "get_settings_reply",
    "get_timezone_menu_reply",
    "handle_consent_action",
    "handle_consent_manage_action",
    "handle_custom_quiet_hours_text",
    "handle_reminder_callback",
    "handle_reminder_callback_reply",
    "handle_skip_followup_callback",
    "handle_skip_reason_callback",
    "has_active_flow",
    "start_custom_quiet_hours_flow",
    "start_doctor_bind",
    "start_patient_invite",
    "upsert_dialog_state",
]
