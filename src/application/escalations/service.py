from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import (
    append_doctor_audit,
    append_event_log,
    insert_outbox_in_tx,
    safe_dispatch,
)
from application.ports import InlineButton, OutboundMessage, TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.errors import InvalidStateTransitionError, NotFoundError
from domain.escalation import EscalationReason, EscalationStatus
from domain.ids import (
    ConsultationId,
    DoctorId,
    EscalationId,
    OutboxId,
    PatientId,
    PatientPseudoId,
)
from domain.protocol.schema import TriageLevel
from i18n import t
from infrastructure.clock import Clock
from infrastructure.db.models import Consultation, Doctor, Escalation, Patient


@dataclass(frozen=True, slots=True)
class CreateEscalationTxResult:
    escalation_id: EscalationId
    created: bool
    outbox_id: OutboxId | None


@dataclass(frozen=True, slots=True)
class CreateEscalationResult:
    escalation_id: EscalationId
    created: bool
    outbox_ids: tuple[OutboxId, ...]


@dataclass(frozen=True, slots=True)
class EscalationActionResult:
    escalation_id: EscalationId
    status: EscalationStatus
    changed: bool


@dataclass(frozen=True, slots=True)
class SlaCheckResult:
    consultation_id: ConsultationId
    escalated: bool
    escalation_id: EscalationId | None
    outbox_ids: tuple[OutboxId, ...]


async def create_escalation_in_tx(
    session: AsyncSession,
    *,
    patient: Patient,
    reason: EscalationReason,
    level: TriageLevel,
    context: Mapping[str, object],
    dedup_key: str | None,
    now: datetime,
    base_url: str = "http://localhost",
) -> CreateEscalationTxResult:
    """Создаёт эскалацию и уведомление врачу в outbox в рамках текущей транзакции."""
    new_id = uuid4()
    if dedup_key is not None:
        stmt = (
            postgresql.insert(Escalation)
            .values(
                id=new_id,
                patient_id=patient.id,
                doctor_id=patient.doctor_id,
                reason=reason.value,
                level=level.value,
                context=dict(context),
                status=EscalationStatus.OPEN.value,
                dedup_key=dedup_key,
                created_at=now,
            )
            .on_conflict_do_nothing(index_elements=["dedup_key"])
            .returning(Escalation.id)
        )
        inserted_id = await session.scalar(stmt)
        if inserted_id is None:
            existing_id = await session.scalar(
                select(Escalation.id).where(Escalation.dedup_key == dedup_key)
            )
            if existing_id is None:
                raise NotFoundError("Existing escalation vanished after dedup conflict.")
            return CreateEscalationTxResult(
                escalation_id=EscalationId(existing_id),
                created=False,
                outbox_id=None,
            )
        esc_id = EscalationId(inserted_id)
    else:
        esc = Escalation(
            id=new_id,
            patient_id=patient.id,
            doctor_id=patient.doctor_id,
            reason=reason.value,
            level=level.value,
            context=dict(context),
            status=EscalationStatus.OPEN.value,
            dedup_key=None,
            created_at=now,
        )
        session.add(esc)
        await session.flush()
        esc_id = EscalationId(esc.id)

    append_event_log(
        session,
        now=now,
        actor_type="system",
        patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
        event_type="escalation_created",
        payload={
            "escalation_id": str(esc_id),
            "reason": reason.value,
            "level": level.value,
        },
    )

    outbox_id: OutboxId | None = None
    doctor = await session.get(Doctor, patient.doctor_id)
    if doctor is not None and doctor.is_active and doctor.telegram_chat_id is not None:
        alert_key = (
            "doctor_alert_urgent" if level is TriageLevel.URGENT else "doctor_alert_escalation"
        )
        alert_text = t(
            alert_key,
            patient_ref=str(patient.pseudo_id)[:8],
            reason=t(f"alert_reason_{reason.value}"),
            cabinet_url=f"{base_url.rstrip('/')}/patients/{patient.id}",
        )
        alert_msg = OutboundMessage(
            text=alert_text,
            buttons=((InlineButton(text=t("btn_doctor_ack"), callback_data=f"e:{esc_id.hex}:a"),),),
        )
        outbox_id = await insert_outbox_in_tx(
            session,
            recipient_type="doctor",
            recipient_id=doctor.id,
            message=alert_msg,
            dedup_key=f"esc_alert:{esc_id.hex}",
            now=now,
        )

    return CreateEscalationTxResult(escalation_id=esc_id, created=True, outbox_id=outbox_id)


async def create_escalation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    reason: EscalationReason,
    level: TriageLevel,
    context: Mapping[str, object],
    dedup_key: str | None = None,
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> CreateEscalationResult:
    now = clock.now()
    async with uow_factory() as uow:
        patient = await uow.session.get(Patient, patient_id)
        if patient is None:
            raise NotFoundError("Patient not found.")
        tx_res = await create_escalation_in_tx(
            uow.session,
            patient=patient,
            reason=reason,
            level=level,
            context=context,
            dedup_key=dedup_key,
            now=now,
            base_url=base_url,
        )
        await uow.commit()

    outbox_ids = (tx_res.outbox_id,) if tx_res.outbox_id is not None else ()
    if dispatcher is not None:
        for oid in outbox_ids:
            await safe_dispatch(
                dispatcher.enqueue_deliver_outbox(oid),
                task_name="deliver_outbox",
            )
    return CreateEscalationResult(
        escalation_id=tx_res.escalation_id,
        created=tx_res.created,
        outbox_ids=outbox_ids,
    )


async def ack_escalation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    escalation_id: EscalationId,
    doctor_id: DoctorId,
) -> EscalationActionResult:
    now = clock.now()
    async with uow_factory() as uow:
        esc = await uow.session.scalar(
            select(Escalation).where(Escalation.id == escalation_id).with_for_update()
        )
        if esc is None or esc.doctor_id != doctor_id:
            raise NotFoundError("Escalation not found.")
        if esc.status == EscalationStatus.CLOSED.value:
            raise InvalidStateTransitionError("Cannot acknowledge a closed escalation.")
        if esc.status == EscalationStatus.ACK.value:
            return EscalationActionResult(
                escalation_id=EscalationId(esc.id),
                status=EscalationStatus.ACK,
                changed=False,
            )

        esc.status = EscalationStatus.ACK.value
        esc.acked_at = now
        pseudo_id = await uow.session.scalar(
            select(Patient.pseudo_id).where(Patient.id == esc.patient_id)
        )
        append_event_log(
            uow.session,
            now=now,
            actor_type="doctor",
            actor_id=doctor_id,
            patient_pseudo_id=PatientPseudoId(pseudo_id) if pseudo_id is not None else None,
            event_type="escalation_acked",
            payload={"escalation_id": str(esc.id)},
        )
        append_doctor_audit(
            uow.session,
            now=now,
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="ack_escalation",
            entity="escalation",
            entity_id=esc.id,
        )
        await uow.commit()
        return EscalationActionResult(
            escalation_id=EscalationId(esc.id),
            status=EscalationStatus.ACK,
            changed=True,
        )


async def close_escalation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    escalation_id: EscalationId,
    doctor_id: DoctorId,
) -> EscalationActionResult:
    now = clock.now()
    async with uow_factory() as uow:
        esc = await uow.session.scalar(
            select(Escalation).where(Escalation.id == escalation_id).with_for_update()
        )
        if esc is None or esc.doctor_id != doctor_id:
            raise NotFoundError("Escalation not found.")
        if esc.status == EscalationStatus.CLOSED.value:
            return EscalationActionResult(
                escalation_id=EscalationId(esc.id),
                status=EscalationStatus.CLOSED,
                changed=False,
            )

        esc.status = EscalationStatus.CLOSED.value
        esc.closed_at = now
        pseudo_id = await uow.session.scalar(
            select(Patient.pseudo_id).where(Patient.id == esc.patient_id)
        )
        append_event_log(
            uow.session,
            now=now,
            actor_type="doctor",
            actor_id=doctor_id,
            patient_pseudo_id=PatientPseudoId(pseudo_id) if pseudo_id is not None else None,
            event_type="escalation_closed",
            payload={"escalation_id": str(esc.id)},
        )
        append_doctor_audit(
            uow.session,
            now=now,
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="close_escalation",
            entity="escalation",
            entity_id=esc.id,
        )
        await uow.commit()
        return EscalationActionResult(
            escalation_id=EscalationId(esc.id),
            status=EscalationStatus.CLOSED,
            changed=True,
        )


async def check_consultation_sla_timeout(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    consultation_id: ConsultationId,
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> SlaCheckResult:
    now = clock.now()
    async with uow_factory() as uow:
        cons = await uow.session.scalar(
            select(Consultation).where(Consultation.id == consultation_id).with_for_update()
        )
        if (
            cons is None
            or cons.status != "queued"
            or cons.first_response_at is not None
            or cons.sla_deadline_at is None
            or now < cons.sla_deadline_at
        ):
            return SlaCheckResult(
                consultation_id=consultation_id,
                escalated=False,
                escalation_id=None,
                outbox_ids=(),
            )

        patient = await uow.session.get(Patient, cons.patient_id)
        if patient is None or patient.status == "withdrawn" or patient.deleted_at is not None:
            return SlaCheckResult(
                consultation_id=consultation_id,
                escalated=False,
                escalation_id=None,
                outbox_ids=(),
            )

        tx_res = await create_escalation_in_tx(
            uow.session,
            patient=patient,
            reason=EscalationReason.SLA,
            level=TriageLevel.CONTACT_DOCTOR,
            context={"consultation_id": str(consultation_id)},
            dedup_key=f"sla:{consultation_id.hex}",
            now=now,
            base_url=base_url,
        )
        await uow.commit()

    outbox_ids = (tx_res.outbox_id,) if tx_res.outbox_id is not None else ()
    if dispatcher is not None and tx_res.created:
        for oid in outbox_ids:
            await safe_dispatch(
                dispatcher.enqueue_deliver_outbox(oid),
                task_name="deliver_outbox",
            )
    return SlaCheckResult(
        consultation_id=consultation_id,
        escalated=tx_res.created,
        escalation_id=tx_res.escalation_id,
        outbox_ids=outbox_ids,
    )


__all__ = [
    "CreateEscalationResult",
    "CreateEscalationTxResult",
    "EscalationActionResult",
    "SlaCheckResult",
    "ack_escalation",
    "check_consultation_sla_timeout",
    "close_escalation",
    "create_escalation",
    "create_escalation_in_tx",
]
