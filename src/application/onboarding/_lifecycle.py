from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, select, update

from application.audit import append_doctor_audit, append_event_log, safe_dispatch
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.errors import ConsentRequiredError, InvalidStateTransitionError, NotFoundError
from domain.ids import DoctorId, PatientId, PatientPseudoId
from infrastructure.clock import Clock
from infrastructure.db.models import (
    CheckinResponse,
    Consent,
    Consultation,
    ConsultationAttachment,
    ConsultationMessage,
    DialogState,
    Escalation,
    Invite,
    LlmArtifact,
    MetricEntry,
    Outbox,
    Patient,
    Plan,
    PlanVersion,
    ReminderOccurrence,
    TriageSession,
)
from infrastructure.logging import get_logger
from infrastructure.storage import AttachmentPathError, AttachmentStorage, StorageError

logger = get_logger(__name__)

DELETED_PATIENT_DISPLAY_NAME: str = "Удалённый пациент"


@dataclass(frozen=True, slots=True)
class TogglePauseResult:
    patient_id: PatientId
    status: str
    changed: bool


@dataclass(frozen=True, slots=True)
class StopResult:
    patient_id: PatientId
    cancelled_occurrences: int
    cancelled_outbox: int


@dataclass(frozen=True, slots=True)
class DeleteResult:
    patient_id: PatientId
    cancelled_occurrences: int
    cancelled_outbox: int
    deleted_attachment_records: int
    deleted_attachment_files: int
    failed_attachment_files: int


@dataclass(frozen=True, slots=True)
class ToggleMedNamesResult:
    patient_id: PatientId
    show_medication_names: bool


async def toggle_pause(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    paused: bool,
    actor_doctor_id: DoctorId | None = None,
    dispatcher: TaskDispatcher | None = None,
) -> TogglePauseResult:
    """Переключает паузу пациента и синхронно обновляет статус плана."""
    now = clock.now()
    target = "paused" if paused else "active"
    changed = False

    async with uow_factory() as uow:
        patient = await uow.session.scalar(
            select(Patient).where(Patient.id == patient_id).with_for_update()
        )
        if patient is None or (
            actor_doctor_id is not None and patient.doctor_id != actor_doctor_id
        ):
            raise NotFoundError("Patient not found.")
        if patient.status not in ("active", "paused"):
            raise InvalidStateTransitionError(
                f"Cannot toggle pause from patient status '{patient.status}'."
            )

        if patient.status == target:
            # При возобновлении выравниваем рассинхронизированный статус плана
            if not paused:
                reconciled = (
                    await uow.session.scalars(
                        update(Plan)
                        .where(Plan.patient_id == patient.id, Plan.status == "paused")
                        .values(status="active", updated_at=now)
                        .returning(Plan.id)
                    )
                ).all()
                if reconciled:
                    changed = True
                    await uow.commit()
        else:
            patient.status = target
            await uow.session.execute(
                update(Plan)
                .where(Plan.patient_id == patient.id, Plan.status.in_(("active", "paused")))
                .values(status=target, updated_at=now)
            )
            if actor_doctor_id is not None:
                append_doctor_audit(
                    uow.session,
                    now=now,
                    doctor_id=actor_doctor_id,
                    actor_kind="doctor",
                    action="pause_patient" if paused else "resume_patient",
                    entity="patient",
                    entity_id=patient.id,
                )
            append_event_log(
                uow.session,
                now=now,
                actor_type="doctor" if actor_doctor_id is not None else "patient",
                actor_id=actor_doctor_id,
                patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
                event_type="patient_paused" if paused else "patient_resumed",
                payload={"status": target},
            )
            changed = True
            await uow.commit()

    if changed and not paused and dispatcher is not None:
        await safe_dispatch(
            dispatcher.enqueue_materialize_reminders(),
            task_name="materialize_reminders",
        )
    return TogglePauseResult(patient_id=patient_id, status=target, changed=changed)


async def withdraw_consent_stop(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
) -> StopResult:
    """Отзывает согласие (/stop), отменяет открытые напоминания/outbox и закрывает консультации."""
    now = clock.now()
    async with uow_factory() as uow:
        patient = await uow.session.scalar(
            select(Patient).where(Patient.id == patient_id).with_for_update()
        )
        if patient is None:
            raise NotFoundError("Patient not found.")

        patient.status = "withdrawn"
        patient.telegram_user_id = None
        await uow.session.execute(
            update(Plan)
            .where(Plan.patient_id == patient.id, Plan.status == "active")
            .values(status="paused", updated_at=now)
        )
        await uow.session.execute(
            update(Consent)
            .where(Consent.patient_id == patient.id, Consent.withdrawn_at.is_(None))
            .values(withdrawn_at=now)
        )
        occ_ids = (
            await uow.session.scalars(
                update(ReminderOccurrence)
                .where(
                    ReminderOccurrence.patient_id == patient.id,
                    ReminderOccurrence.status.in_(("scheduled", "snoozed", "sent")),
                )
                .values(status="cancelled", closed_at=now)
                .returning(ReminderOccurrence.id)
            )
        ).all()
        box_ids = (
            await uow.session.scalars(
                update(Outbox)
                .where(
                    Outbox.recipient_type == "patient",
                    Outbox.recipient_id == patient.id,
                    Outbox.status.in_(("pending", "failed")),
                )
                .values(status="cancelled")
                .returning(Outbox.id)
            )
        ).all()
        await uow.session.execute(
            update(Consultation)
            .where(Consultation.patient_id == patient.id, Consultation.status != "closed")
            .values(status="closed", sla_deadline_at=None, closed_at=now)
        )
        await uow.session.execute(delete(DialogState).where(DialogState.patient_id == patient.id))

        append_event_log(
            uow.session,
            now=now,
            actor_type="patient",
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="consent_withdrawn_stop",
            payload={"cancelled_occurrences": len(occ_ids), "cancelled_outbox": len(box_ids)},
        )
        await uow.commit()

    return StopResult(
        patient_id=patient_id,
        cancelled_occurrences=len(occ_ids),
        cancelled_outbox=len(box_ids),
    )


async def erase_patient_data_delete(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    storage: AttachmentStorage | None = None,
    actor_type: Literal["patient", "system"] = "patient",
) -> DeleteResult:
    """Выполняет полное обезличивание и удаление персональных данных пациента (/delete)."""
    now = clock.now()
    storage_keys: list[str] = []

    async with uow_factory() as uow:
        patient = await uow.session.scalar(
            select(Patient).where(Patient.id == patient_id).with_for_update()
        )
        if patient is None:
            raise NotFoundError("Patient not found.")
        pseudo_id = PatientPseudoId(patient.pseudo_id)

        patient.status = "withdrawn"
        patient.deleted_at = now
        plan_ids_q = select(Plan.id).where(Plan.patient_id == patient.id)
        await uow.session.execute(
            update(Plan)
            .where(Plan.patient_id == patient.id, Plan.status.in_(("active", "paused")))
            .values(status="completed", updated_at=now)
        )
        await uow.session.execute(
            update(PlanVersion).where(PlanVersion.plan_id.in_(plan_ids_q)).values(change_note="")
        )
        await uow.session.execute(
            update(Consent)
            .where(Consent.patient_id == patient.id, Consent.withdrawn_at.is_(None))
            .values(withdrawn_at=now)
        )

        occ_ids = (
            await uow.session.scalars(
                update(ReminderOccurrence)
                .where(
                    ReminderOccurrence.patient_id == patient.id,
                    ReminderOccurrence.status.in_(("scheduled", "snoozed", "sent")),
                )
                .values(status="cancelled", closed_at=now)
                .returning(ReminderOccurrence.id)
            )
        ).all()
        await uow.session.execute(
            update(Consultation)
            .where(Consultation.patient_id == patient.id, Consultation.status != "closed")
            .values(status="closed", sla_deadline_at=None, closed_at=now)
        )
        box_ids = (
            await uow.session.scalars(
                update(Outbox)
                .where(
                    Outbox.recipient_type == "patient",
                    Outbox.recipient_id == patient.id,
                    Outbox.status.in_(("pending", "failed")),
                )
                .values(status="cancelled", payload={})
                .returning(Outbox.id)
            )
        ).all()
        await uow.session.execute(
            update(Outbox)
            .where(Outbox.recipient_type == "patient", Outbox.recipient_id == patient.id)
            .values(payload={})
        )

        # Отмена и очистка doctor-outbox, связанных с консультациями и эскалациями пациента
        cons_ids = list(
            (
                await uow.session.scalars(
                    select(Consultation.id).where(Consultation.patient_id == patient.id)
                )
            ).all()
        )
        esc_ids = list(
            (
                await uow.session.scalars(
                    select(Escalation.id).where(Escalation.patient_id == patient.id)
                )
            ).all()
        )
        doctor_outbox_keys = [f"cons_open:{cid.hex}" for cid in cons_ids] + [
            f"esc_alert:{eid.hex}" for eid in esc_ids
        ]
        doc_box_ids: list[UUID] = []
        if doctor_outbox_keys:
            doc_box_ids = list(
                (
                    await uow.session.scalars(
                        update(Outbox)
                        .where(
                            Outbox.recipient_type == "doctor",
                            Outbox.dedup_key.in_(doctor_outbox_keys),
                            Outbox.status.in_(("pending", "failed")),
                        )
                        .values(status="cancelled", payload={})
                        .returning(Outbox.id)
                    )
                ).all()
            )
            await uow.session.execute(
                update(Outbox)
                .where(
                    Outbox.recipient_type == "doctor",
                    Outbox.dedup_key.in_(doctor_outbox_keys),
                )
                .values(payload={})
            )
        total_cancelled_outbox = len(box_ids) + len(doc_box_ids)

        # Получение ключей вложений и удаление чувствительных записей в порядке внешних ключей
        cons_ids_q = select(Consultation.id).where(Consultation.patient_id == patient.id)
        msg_ids_q = select(ConsultationMessage.id).where(
            ConsultationMessage.consultation_id.in_(cons_ids_q)
        )
        storage_keys = list(
            (
                await uow.session.scalars(
                    select(ConsultationAttachment.storage_key).where(
                        ConsultationAttachment.message_id.in_(msg_ids_q)
                    )
                )
            ).all()
        )
        await uow.session.execute(
            delete(ConsultationAttachment).where(ConsultationAttachment.message_id.in_(msg_ids_q))
        )
        await uow.session.execute(
            delete(ConsultationMessage).where(ConsultationMessage.consultation_id.in_(cons_ids_q))
        )
        await uow.session.execute(delete(Invite).where(Invite.patient_id == patient.id))
        await uow.session.execute(delete(DialogState).where(DialogState.patient_id == patient.id))
        await uow.session.execute(
            delete(CheckinResponse).where(CheckinResponse.patient_id == patient.id)
        )
        await uow.session.execute(delete(MetricEntry).where(MetricEntry.patient_id == patient.id))
        await uow.session.execute(delete(LlmArtifact).where(LlmArtifact.patient_id == patient.id))

        await uow.session.execute(
            update(TriageSession).where(TriageSession.patient_id == patient.id).values(inputs={})
        )
        await uow.session.execute(
            update(Escalation)
            .where(Escalation.patient_id == patient.id, Escalation.status != "closed")
            .values(status="closed", closed_at=now, context={})
        )
        await uow.session.execute(
            update(Escalation).where(Escalation.patient_id == patient.id).values(context={})
        )

        # Обезличивание карточки пациента; event_log сохраняется по pseudo_id
        patient.display_name = DELETED_PATIENT_DISPLAY_NAME
        patient.telegram_user_id = None
        patient.quiet_hours = None

        append_event_log(
            uow.session,
            now=now,
            actor_type=actor_type,
            patient_pseudo_id=pseudo_id,
            event_type="patient_data_erased",
            payload={
                "cancelled_occurrences": len(occ_ids),
                "cancelled_outbox": total_cancelled_outbox,
                "deleted_attachments": len(storage_keys),
            },
        )
        await uow.commit()

    # Удаление файлов на диске выполняется после коммита в режиме best-effort
    deleted_files = 0
    failed_files = 0
    if storage is not None:
        for key in storage_keys:
            try:
                if await asyncio.to_thread(storage.delete, key):
                    deleted_files += 1
            except (StorageError, AttachmentPathError) as exc:
                failed_files += 1
                logger.warning(
                    "patient_attachment_unlink_failed",
                    patient_pseudo_id=str(pseudo_id),
                    error_type=type(exc).__name__,
                )

    return DeleteResult(
        patient_id=patient_id,
        cancelled_occurrences=len(occ_ids),
        cancelled_outbox=total_cancelled_outbox,
        deleted_attachment_records=len(storage_keys),
        deleted_attachment_files=deleted_files,
        failed_attachment_files=failed_files,
    )


async def toggle_medication_names(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    show: bool,
) -> ToggleMedNamesResult:
    now = clock.now()
    async with uow_factory() as uow:
        patient = await uow.session.scalar(
            select(Patient).where(Patient.id == patient_id).with_for_update()
        )
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.status == "withdrawn":
            raise ConsentRequiredError("Consent withdrawn.")
        patient.show_medication_names = show
        append_event_log(
            uow.session,
            now=now,
            actor_type="patient",
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="med_names_toggled",
            payload={"show_medication_names": show},
        )
        await uow.commit()
    return ToggleMedNamesResult(patient_id=patient_id, show_medication_names=show)
