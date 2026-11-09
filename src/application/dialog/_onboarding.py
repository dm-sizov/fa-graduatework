from __future__ import annotations

from typing import Literal

from application import onboarding as ob
from application.dialog._state import (
    CONSENT_TTL_MINUTES,
    DialogReply,
    DoctorBindPort,
    clear_dialog_state,
    get_active_dialog,
    upsert_dialog_state,
)
from application.ports import InlineButton, TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain import errors, ids
from i18n import t
from infrastructure.clock import Clock
from infrastructure.logging import get_logger
from infrastructure.storage import AttachmentStorage

logger = get_logger(__name__)


def _consent_buttons(rem: bool, doc: bool) -> tuple[tuple[InlineButton, ...], ...]:
    b_rem = InlineButton(
        t("btn_consent_reminders_on" if rem else "btn_consent_reminders_off"), "c:rem"
    )
    b_doc = InlineButton(t("btn_consent_doctor_on" if doc else "btn_consent_doctor_off"), "c:doc")
    b_ok, b_no = (
        InlineButton(t("btn_consent_confirm"), "c:ok"),
        InlineButton(t("btn_consent_decline"), "c:no"),
    )
    return ((b_rem,), (b_doc,), (b_ok, b_no))


def _consent_prompt_text() -> str:
    keys = (
        "onboarding_disclaimer",
        "onboarding_telegram_warning",
        "onboarding_consent_prompt",
        "onboarding_consent_reminders",
        "onboarding_consent_doctor",
    )
    return "\n\n".join(t(k) for k in keys)


async def get_pending_consent_reply(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, patient_id: ids.PatientId
) -> DialogReply:
    """Повторно открывает экран раздельных согласий для непривязанного к плану пациента."""
    active = await get_active_dialog(uow_factory, clock, patient_id=patient_id)
    data = active[2] if active is not None and active[0] == "consent" else {}
    rem, doc = bool(data.get("reminders", False)), bool(data.get("doctor_sharing", False))
    await _save_consent(uow_factory, clock, patient_id, rem, doc)
    return DialogReply(_consent_prompt_text(), _consent_buttons(rem, doc))


async def _save_consent(
    uow_factory: UnitOfWorkFactory, clock: Clock, patient_id: ids.PatientId, rem: bool, doc: bool
) -> None:
    data: dict[str, object] = {"reminders": rem, "doctor_sharing": doc}
    await upsert_dialog_state(
        uow_factory,
        clock,
        patient_id=patient_id,
        flow="consent",
        step="pending",
        data=data,
        ttl_minutes=CONSENT_TTL_MINUTES,
    )


async def start_patient_invite(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, raw_token: str, telegram_user_id: int
) -> DialogReply:
    """Активирует одноразовый инвайт пациента и запускает экран раздельных согласий."""
    try:
        res = await ob.consume_invite(
            uow_factory, clock, raw_token=raw_token, telegram_user_id=telegram_user_id
        )
    except errors.DomainError:
        logger.info("patient_invite_rejected")
        return DialogReply(text=t("onboarding_invalid_invite"))
    if res.status in ("active", "paused"):
        await clear_dialog_state(uow_factory, patient_id=res.patient_id)
        return DialogReply(text=t("onboarding_complete"), reply_keyboard="menu")
    await _save_consent(uow_factory, clock, res.patient_id, False, False)
    text = "\n\n".join(
        (
            t("onboarding_welcome", display_name=res.display_name),
            _consent_prompt_text(),
        )
    )
    return DialogReply(text, _consent_buttons(False, False))


async def start_doctor_bind(
    *, doctor_binder: DoctorBindPort | None, raw_token: str, telegram_chat_id: int
) -> DialogReply:
    """Привязывает чат врача через DoctorBindPort с безопасным отказом при ошибке."""
    clean = raw_token.strip()
    if doctor_binder is None or not clean:
        logger.info("doctor_bind_rejected", reason="unavailable_or_empty")
        return DialogReply(text=t("doctor_bind_invalid"))
    res = await doctor_binder.bind_doctor_telegram(
        raw_token=clean, telegram_chat_id=telegram_chat_id
    )
    if res.bound and res.doctor_name:
        return DialogReply(text=t("doctor_bind_success", doctor_name=res.doctor_name))
    logger.info("doctor_bind_rejected", reason="invalid_token")
    return DialogReply(text=t("doctor_bind_invalid"))


async def handle_consent_action(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    patient_status: str | None,
    action: Literal["rem", "doc", "ok", "no"],
    dispatcher: TaskDispatcher | None = None,
) -> DialogReply:
    if patient_status == "withdrawn":
        return DialogReply(text=t("error_consent_withdrawn"))
    if patient_status != "invited":
        return DialogReply(text=t("onboarding_complete"), reply_keyboard="menu")
    if action == "no":
        await clear_dialog_state(uow_factory, patient_id=patient_id)
        return DialogReply(text=t("onboarding_declined"))
    active = await get_active_dialog(uow_factory, clock, patient_id=patient_id)
    data = active[2] if active is not None and active[0] == "consent" else {}
    rem, doc = bool(data.get("reminders", False)), bool(data.get("doctor_sharing", False))
    if action in ("rem", "doc"):
        rem, doc = (not rem, doc) if action == "rem" else (rem, not doc)
        await _save_consent(uow_factory, clock, patient_id, rem, doc)
        return DialogReply(_consent_prompt_text(), _consent_buttons(rem, doc), edit_message=True)
    if rem and doc:
        await ob.record_consents(
            uow_factory,
            clock,
            patient_id=patient_id,
            reminders_accepted=True,
            doctor_sharing_accepted=True,
            dispatcher=dispatcher,
        )
        await clear_dialog_state(uow_factory, patient_id=patient_id)
        return DialogReply(text=t("onboarding_complete"), reply_keyboard="menu")
    return DialogReply(t("onboarding_consent_required"), _consent_buttons(rem, doc))


def get_pause_prompt(patient_status: str | None) -> DialogReply:
    if patient_status == "paused":
        return DialogReply(
            "Напоминания сейчас приостановлены. Возобновить их по вашему плану лечения?",
            (
                (
                    InlineButton(t("btn_confirm_resume"), "p:resume"),
                    InlineButton(t("btn_cancel"), "p:cancel"),
                ),
            ),
        )
    return DialogReply(
        t("pause_prompt"),
        (
            (
                InlineButton(t("btn_confirm_pause"), "p:pause"),
                InlineButton(t("btn_cancel"), "p:cancel"),
            ),
        ),
    )


async def handle_consent_manage_action(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    action: Literal["pause", "resume", "stop_ok", "del_step2", "del_ok", "cancel"],
    storage: AttachmentStorage,
    dispatcher: TaskDispatcher | None = None,
) -> DialogReply:
    """Выполняет управление паузой, отзывом согласия и 2-шаговым удалением."""
    if action == "cancel":
        await clear_dialog_state(uow_factory, patient_id=patient_id)
        return DialogReply(text=t("action_cancelled"), edit_message=True)
    if action in ("pause", "resume"):
        is_pause = action == "pause"
        try:
            await ob.toggle_pause(
                uow_factory,
                clock,
                patient_id=patient_id,
                paused=is_pause,
                dispatcher=None if is_pause else dispatcher,
            )
        except errors.InvalidStateTransitionError:
            return DialogReply(text=t("action_cancelled"))
        return DialogReply(text=t("pause_activated" if is_pause else "resume_activated"))
    if action == "stop_ok":
        active = await get_active_dialog(uow_factory, clock, patient_id=patient_id)
        if active is None or active[0] != "stop" or active[1] != "confirm":
            return DialogReply(text=t("action_cancelled"), edit_message=True)
        await clear_dialog_state(uow_factory, patient_id=patient_id)
        await ob.withdraw_consent_stop(uow_factory, clock, patient_id=patient_id)
        return DialogReply(text=t("stop_completed"), reply_keyboard="remove")
    if action == "del_step2":
        await upsert_dialog_state(
            uow_factory, clock, patient_id=patient_id, flow="delete", step="confirm_step2", data={}
        )
        b1, b2 = (
            InlineButton(t("btn_confirm_delete_step2"), "p:del_ok"),
            InlineButton(t("btn_cancel"), "p:cancel"),
        )
        return DialogReply(t("delete_confirm_step2"), ((b1,), (b2,)))
    active = await get_active_dialog(uow_factory, clock, patient_id=patient_id)
    if active is None or active[0] != "delete" or active[1] != "confirm_step2":
        return DialogReply(text=t("action_cancelled"))
    await ob.erase_patient_data_delete(uow_factory, clock, patient_id=patient_id, storage=storage)
    return DialogReply(text=t("delete_completed"), reply_keyboard="remove")
