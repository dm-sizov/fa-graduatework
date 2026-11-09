from __future__ import annotations

from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select

from application.audit import append_event_log
from application.dialog._state import DialogReply, SkipReasonCode, clear_dialog_state
from application.ports import InlineButton, TaskDispatcher
from application.reminders import RecordActionResult
from application.uow import UnitOfWorkFactory
from domain import errors, ids
from i18n import t
from infrastructure.clock import Clock
from infrastructure.db import models as m


class _RecordActionFn(Protocol):
    async def __call__(
        self,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        *,
        patient_id: ids.PatientId,
        occurrence_id: ids.OccurrenceId,
        action: Literal["taken", "skipped", "snoozed"],
        source: Literal["telegram_callback", "simulator"] = "telegram_callback",
        base_url: str = "http://localhost",
        dispatcher: TaskDispatcher | None = None,
    ) -> RecordActionResult: ...


def _skip_reason_buttons(
    occurrence_id: ids.OccurrenceId, *, include_out_of_stock: bool = True
) -> tuple[tuple[InlineButton, ...], ...]:
    occ_hex = occurrence_id.hex
    rows: list[tuple[InlineButton, ...]] = [
        (InlineButton(t("btn_skip_forgot"), f"sr:{occ_hex}:f"),),
        (InlineButton(t("btn_skip_inconvenient"), f"sr:{occ_hex}:t"),),
        (InlineButton(t("btn_skip_side_effect"), f"sr:{occ_hex}:s"),),
    ]
    if include_out_of_stock:
        rows.append((InlineButton(t("btn_skip_out_of_stock"), f"sr:{occ_hex}:m"),))
    return tuple(rows)


def _skip_reason_label(reason: SkipReasonCode) -> str:
    keys: dict[SkipReasonCode, str] = {
        "forgot": "btn_skip_forgot",
        "inconvenient_time": "btn_skip_inconvenient",
        "side_effect": "btn_skip_side_effect",
        "out_of_stock": "btn_skip_out_of_stock",
    }
    return t(keys[reason])


async def handle_reminder_callback_reply(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    occurrence_id: ids.OccurrenceId,
    action: Literal["taken", "skipped", "snoozed"],
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
    record_action_fn: _RecordActionFn,
) -> DialogReply:
    try:
        res = await record_action_fn(
            uow_factory,
            clock,
            patient_id=patient_id,
            occurrence_id=occurrence_id,
            action=action,
            base_url=base_url,
            dispatcher=dispatcher,
        )
    except errors.ForbiddenError:
        return DialogReply(text=t("error_unauthorized_callback"))
    except errors.ConsentRequiredError:
        return DialogReply(text=t("error_consent_withdrawn"))
    except errors.NotFoundError:
        return DialogReply(text=t("reminder_already_closed"))
    if res.message_key == "reminder_snoozed" and res.next_send_at and res.snooze_minutes:
        async with uow_factory() as uow:
            pat = await uow.session.get(m.Patient, patient_id)
            tz_name = pat.timezone if pat is not None else "Europe/Moscow"
        next_time = res.next_send_at.astimezone(ZoneInfo(tz_name)).strftime("%H:%M")
        return DialogReply(
            text=t("reminder_snoozed", minutes=res.snooze_minutes, next_time=next_time)
        )
    if action == "skipped" and res.changed:
        include_out_of_stock = True
        async with uow_factory() as uow:
            occ = await uow.session.get(m.ReminderOccurrence, occurrence_id)
            if occ is not None:
                item = await uow.session.get(m.PlanItem, occ.plan_item_id)
                if item is not None and item.kind != "medication":
                    include_out_of_stock = False
        text = f"{t('reminder_marked_skipped')}\n\n{t('skip_reason_prompt')}"
        return DialogReply(
            text=text,
            buttons=_skip_reason_buttons(occurrence_id, include_out_of_stock=include_out_of_stock),
        )
    return DialogReply(text=t(res.message_key))


async def handle_reminder_callback(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    occurrence_id: ids.OccurrenceId,
    action: Literal["taken", "skipped", "snoozed"],
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
    record_action_fn: _RecordActionFn,
) -> str:
    try:
        res = await record_action_fn(
            uow_factory,
            clock,
            patient_id=patient_id,
            occurrence_id=occurrence_id,
            action=action,
            base_url=base_url,
            dispatcher=dispatcher,
        )
    except errors.ForbiddenError:
        return t("error_unauthorized_callback")
    except errors.ConsentRequiredError:
        return t("error_consent_withdrawn")
    except errors.NotFoundError:
        return t("reminder_already_closed")
    if res.message_key == "reminder_snoozed" and res.next_send_at and res.snooze_minutes:
        async with uow_factory() as uow:
            pat = await uow.session.get(m.Patient, patient_id)
            tz_name = pat.timezone if pat is not None else "Europe/Moscow"
        next_time = res.next_send_at.astimezone(ZoneInfo(tz_name)).strftime("%H:%M")
        return t("reminder_snoozed", minutes=res.snooze_minutes, next_time=next_time)
    return t(res.message_key)


async def handle_skip_reason_callback(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    occurrence_id: ids.OccurrenceId,
    reason: SkipReasonCode,
) -> DialogReply:
    """Идемпотентно сохраняет причину пропуска напоминания и при необходимости предлагает опрос."""
    now = clock.now()
    async with uow_factory() as uow:
        occ = await uow.session.get(m.ReminderOccurrence, occurrence_id)
        pat = await uow.session.get(m.Patient, patient_id)
        if occ is None or pat is None or occ.patient_id != patient_id:
            return DialogReply(text=t("error_unauthorized_callback"))
        if occ.status != "skipped":
            return DialogReply(text=t("action_cancelled"))
        existing = (
            await uow.session.scalars(
                select(m.EventLog).where(
                    m.EventLog.patient_pseudo_id == pat.pseudo_id,
                    m.EventLog.type == "skip_reason_recorded",
                )
            )
        ).all()
        already_recorded = any(
            row.payload.get("occurrence_id") == str(occurrence_id) for row in existing
        )
        if not already_recorded:
            append_event_log(
                uow.session,
                now=now,
                actor_type="patient",
                patient_pseudo_id=ids.PatientPseudoId(pat.pseudo_id),
                event_type="skip_reason_recorded",
                payload={"occurrence_id": str(occurrence_id), "reason": reason},
            )
            await uow.commit()
    if reason == "side_effect":
        occ_hex = occurrence_id.hex
        buttons = (
            (InlineButton(t("btn_take_checkin"), f"sf:{occ_hex}:c"),),
            (InlineButton(t("btn_ask_doctor"), f"sf:{occ_hex}:a"),),
        )
        return DialogReply(
            text=t("skip_reason_side_effect_followup"),
            buttons=buttons,
            edit_message=True,
        )
    return DialogReply(
        text=t("skip_reason_saved", reason_label=_skip_reason_label(reason)),
        edit_message=True,
    )


async def handle_skip_followup_callback(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    occurrence_id: ids.OccurrenceId,
    action: Literal["checkin", "ask"],
) -> DialogReply:
    """Переводит пациента к опросу самочувствия или вопросу врачу после побочного эффекта."""
    async with uow_factory() as uow:
        occ = await uow.session.get(m.ReminderOccurrence, occurrence_id)
        if occ is None or occ.patient_id != patient_id:
            return DialogReply(text=t("error_unauthorized_callback"))
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    from application.dialog import flows as df

    if action == "checkin":
        return await df.start_checkin_flow(
            uow_factory, clock, patient_id=patient_id, mode="checkin"
        )
    return await df.start_ask_flow(uow_factory, clock, patient_id=patient_id)
