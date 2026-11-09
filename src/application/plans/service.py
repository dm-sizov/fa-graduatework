from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import (
    append_doctor_audit,
    append_event_log,
    insert_outbox_in_tx,
    safe_dispatch,
)
from application.plans.queries import (
    CheckinDefRecord,
    MetricDefRecord,
    PlanItemRecord,
    PlanVersionRecord,
    TriageRuleRecord,
    list_plan_versions,
)
from application.ports import OutboundMessage, TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.errors import InvalidStateTransitionError, NotFoundError
from domain.ids import (
    DoctorId,
    OutboxId,
    PatientId,
    PatientPseudoId,
    PlanId,
    PlanVersionId,
    ProtocolTemplateId,
)
from domain.protocol import ProtocolSpec
from i18n import t
from infrastructure.clock import Clock
from infrastructure.db.models import (
    CheckinDef,
    MetricDef,
    Outbox,
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ProtocolTemplate,
    ReminderOccurrence,
    TriageRule,
)
from infrastructure.protocol_files import load_protocol_file

DEFAULT_PROTOCOLS_DIR: Path = Path(__file__).resolve().parents[3] / "protocols"


@dataclass(frozen=True, slots=True)
class ImportProtocolsResult:
    loaded: int
    inserted: int
    skipped: int
    template_ids: tuple[ProtocolTemplateId, ...]


@dataclass(frozen=True, slots=True)
class CreatePlanVersionCommand:
    doctor_id: DoctorId
    patient_id: PatientId
    spec: ProtocolSpec
    template_id: ProtocolTemplateId | None = None
    change_note: str = ""


@dataclass(frozen=True, slots=True)
class CreatePlanVersionResult:
    plan_id: PlanId
    plan_version_id: PlanVersionId
    version_number: int
    cancelled_occurrences: int
    outbox_ids: tuple[OutboxId, ...]


@dataclass(frozen=True, slots=True)
class PlanCompleteResult:
    status: Literal["completed"]
    cancelled_occurrences: int


async def import_system_protocols(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    protocols_dir: Path | None = None,
) -> ImportProtocolsResult:
    """Импортирует все YAML-протоколы каталога; при ошибке хотя бы в одном файле БД не меняется."""
    target_dir = protocols_dir if protocols_dir is not None else DEFAULT_PROTOCOLS_DIR
    yaml_files = sorted(target_dir.glob("*.yaml"))
    specs = [load_protocol_file(path) for path in yaml_files]

    now = clock.now()
    inserted_ids: list[ProtocolTemplateId] = []
    async with uow_factory() as uow:
        for spec in specs:
            stmt = (
                postgresql.insert(ProtocolTemplate)
                .values(
                    id=uuid4(),
                    doctor_id=None,
                    slug=spec.slug,
                    title=spec.title,
                    specialty=spec.specialty,
                    version=spec.version,
                    body=spec.model_dump(mode="json", by_alias=True),
                    is_system=True,
                    is_illustrative=spec.is_illustrative,
                    created_at=now,
                )
                .on_conflict_do_nothing(index_elements=["slug", "version"])
                .returning(ProtocolTemplate.id)
            )
            row_id = await uow.session.scalar(stmt)
            if row_id is not None:
                inserted_ids.append(ProtocolTemplateId(row_id))
        await uow.commit()

    return ImportProtocolsResult(
        loaded=len(specs),
        inserted=len(inserted_ids),
        skipped=len(specs) - len(inserted_ids),
        template_ids=tuple(inserted_ids),
    )


async def create_plan_version_in_tx(
    session: AsyncSession,
    *,
    now: datetime,
    command: CreatePlanVersionCommand,
) -> CreatePlanVersionResult:
    """Создаёт новую версию плана и отменяет будущие старые напоминания в текущей транзакции."""
    spec = command.spec
    outbox_ids: list[OutboxId] = []

    patient = await session.scalar(
        select(Patient)
        .where(Patient.id == command.patient_id, Patient.doctor_id == command.doctor_id)
        .with_for_update()
    )
    if patient is None:
        raise NotFoundError("Patient not found.")
    if patient.status == "withdrawn":
        raise InvalidStateTransitionError("Cannot update plan for withdrawn patient.")

    if command.template_id is not None:
        tpl_id = await session.scalar(
            select(ProtocolTemplate.id).where(
                ProtocolTemplate.id == command.template_id,
                or_(
                    ProtocolTemplate.is_system.is_(True),
                    ProtocolTemplate.doctor_id == command.doctor_id,
                ),
            )
        )
        if tpl_id is None:
            raise NotFoundError("Protocol template not found.")

    plan = await session.scalar(
        select(Plan)
        .where(Plan.patient_id == patient.id, Plan.status.in_(("active", "paused")))
        .order_by(Plan.id.desc())
        .with_for_update()
    )
    if plan is None:
        plan = Plan(
            id=uuid4(),
            patient_id=patient.id,
            template_id=command.template_id,
            status="paused" if patient.status == "paused" else "active",
            current_version_id=None,
            created_at=now,
            updated_at=now,
        )
        session.add(plan)
        await session.flush()
        next_number = 1
    else:
        max_num = await session.scalar(
            select(func.max(PlanVersion.number)).where(PlanVersion.plan_id == plan.id)
        )
        next_number = (max_num or 0) + 1

    new_ver_id = PlanVersionId(uuid4())
    session.add(
        PlanVersion(
            id=new_ver_id,
            plan_id=plan.id,
            number=next_number,
            author_doctor_id=command.doctor_id,
            change_note=command.change_note,
            faq_json=[item.model_dump(mode="json") for item in spec.faq],
            educational_cards_json=[
                card.model_dump(mode="json") for card in spec.educational_cards
            ],
            red_flag_keywords=list(spec.red_flag_keywords),
            triage_default_level=spec.triage_default_level.value,
            created_at=now,
        )
    )
    await session.flush()

    for item in spec.plan_items:
        session.add(
            PlanItem(
                id=uuid4(),
                plan_version_id=new_ver_id,
                kind=item.kind.value,
                title=item.title,
                instructions=item.instructions,
                schedule=item.schedule.model_dump(mode="json"),
                window_minutes=item.window_minutes,
                remind_policy=item.remind_policy.model_dump(mode="json"),
                escalation_policy=item.escalation_policy.model_dump(mode="json"),
            )
        )

    for checkin in spec.checkins:
        session.add(
            CheckinDef(
                id=uuid4(),
                plan_version_id=new_ver_id,
                slug=checkin.slug,
                title=checkin.title,
                schedule=checkin.schedule.model_dump(mode="json"),
                questions=[q.model_dump(mode="json") for q in checkin.questions],
            )
        )

    for metric in spec.metrics:
        session.add(
            MetricDef(
                id=uuid4(),
                plan_version_id=new_ver_id,
                key=metric.key,
                title=metric.title,
                unit=metric.unit,
                min_value=metric.min_value,
                max_value=metric.max_value,
                schedule=(
                    metric.schedule.model_dump(mode="json") if metric.schedule is not None else None
                ),
            )
        )

    for rule in spec.triage_rules:
        session.add(
            TriageRule(
                id=uuid4(),
                plan_version_id=new_ver_id,
                rule_code=rule.code,
                priority=rule.priority,
                # by_alias=True сохраняет ключ "not" для NotCondition в JSONB
                condition=rule.when.model_dump(mode="json", by_alias=True),
                level=rule.level.value,
                message_key=rule.message_key,
                is_red_flag=rule.is_red_flag,
            )
        )

    plan.current_version_id = new_ver_id
    plan.updated_at = now
    if command.template_id is not None:
        plan.template_id = command.template_id

    old_item_ids = select(PlanItem.id).where(PlanItem.plan_version_id != new_ver_id)
    cancelled_rows = (
        await session.scalars(
            update(ReminderOccurrence)
            .where(
                ReminderOccurrence.patient_id == patient.id,
                ReminderOccurrence.status.in_(("scheduled", "snoozed", "sent")),
                ReminderOccurrence.window_end > now,
                ReminderOccurrence.plan_item_id.in_(old_item_ids),
            )
            .values(status="cancelled", closed_at=now)
            .returning(ReminderOccurrence.id)
        )
    ).all()
    cancelled_occurrences = len(cancelled_rows)
    if cancelled_occurrences > 0:
        await session.execute(
            update(Outbox)
            .where(
                Outbox.recipient_type == "patient",
                Outbox.recipient_id == patient.id,
                Outbox.status.in_(("pending", "failed")),
                or_(
                    Outbox.dedup_key.like("rem:%"),
                    Outbox.dedup_key.like("nudge:%"),
                ),
            )
            .values(status="cancelled")
        )

    if patient.status == "active" and patient.telegram_user_id is not None:
        notice = OutboundMessage(
            text=t("plan_updated_notice", version_number=next_number),
        )
        outbox_id = await insert_outbox_in_tx(
            session,
            recipient_type="patient",
            recipient_id=patient.id,
            message=notice,
            dedup_key=f"plan_ver:{new_ver_id.hex}",
            now=now,
        )
        if outbox_id is not None:
            outbox_ids.append(outbox_id)

    append_event_log(
        session,
        now=now,
        actor_type="doctor",
        actor_id=command.doctor_id,
        patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
        event_type="plan_version_created",
        payload={
            "plan_id": str(plan.id),
            "plan_version_id": str(new_ver_id),
            "version_number": next_number,
            "cancelled_occurrences": cancelled_occurrences,
        },
    )
    append_doctor_audit(
        session,
        now=now,
        doctor_id=command.doctor_id,
        actor_kind="doctor",
        action="create_plan_version",
        entity="plan_version",
        entity_id=new_ver_id,
    )
    return CreatePlanVersionResult(
        plan_id=PlanId(plan.id),
        plan_version_id=new_ver_id,
        version_number=next_number,
        cancelled_occurrences=cancelled_occurrences,
        outbox_ids=tuple(outbox_ids),
    )


async def create_plan_version(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    command: CreatePlanVersionCommand,
    *,
    dispatcher: TaskDispatcher | None = None,
) -> CreatePlanVersionResult:
    now = clock.now()
    async with uow_factory() as uow:
        result = await create_plan_version_in_tx(uow.session, now=now, command=command)
        await uow.commit()

    if dispatcher is not None:
        await safe_dispatch(
            dispatcher.enqueue_materialize_reminders(),
            task_name="materialize_reminders",
        )
        for oid in result.outbox_ids:
            await safe_dispatch(
                dispatcher.enqueue_deliver_outbox(oid),
                task_name="deliver_outbox",
            )

    return result


async def complete_plan(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: DoctorId,
    patient_id: PatientId,
    dispatcher: TaskDispatcher | None = None,
) -> PlanCompleteResult:
    """Завершает активный или приостановленный план пациента и отменяет будущие напоминания."""
    now = clock.now()
    outbox_ids: list[OutboxId] = []

    async with uow_factory() as uow:
        s = uow.session
        patient = await s.scalar(
            select(Patient)
            .where(Patient.id == patient_id, Patient.doctor_id == doctor_id)
            .with_for_update()
        )
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.status == "withdrawn":
            raise InvalidStateTransitionError("Cannot complete plan for withdrawn patient.")

        plan = await s.scalar(
            select(Plan)
            .where(Plan.patient_id == patient.id, Plan.status.in_(("active", "paused")))
            .order_by(Plan.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        if plan is None:
            completed_plan = await s.scalar(
                select(Plan.id)
                .where(Plan.patient_id == patient.id, Plan.status == "completed")
                .order_by(Plan.updated_at.desc(), Plan.created_at.desc())
                .limit(1)
            )
            if completed_plan is not None:
                return PlanCompleteResult(status="completed", cancelled_occurrences=0)
            raise NotFoundError("Active plan not found.")

        plan.status = "completed"
        plan.updated_at = now

        cancelled_rows = (
            await s.scalars(
                update(ReminderOccurrence)
                .where(
                    ReminderOccurrence.patient_id == patient.id,
                    ReminderOccurrence.status.in_(("scheduled", "snoozed", "sent")),
                )
                .values(status="cancelled", closed_at=now)
                .returning(ReminderOccurrence.id)
            )
        ).all()
        cancelled_occurrences = len(cancelled_rows)

        await s.execute(
            update(Outbox)
            .where(
                Outbox.recipient_type == "patient",
                Outbox.recipient_id == patient.id,
                Outbox.status.in_(("pending", "failed")),
                or_(Outbox.dedup_key.startswith("rem:"), Outbox.dedup_key.startswith("nudge:")),
            )
            .values(status="cancelled")
        )

        if patient.status in ("active", "paused") and patient.telegram_user_id is not None:
            notice = OutboundMessage(text=t("plan_completed_notice"))
            oid = await insert_outbox_in_tx(
                s,
                recipient_type="patient",
                recipient_id=patient.id,
                message=notice,
                dedup_key=f"plan_complete:{plan.id.hex}",
                now=now,
            )
            if oid is not None:
                outbox_ids.append(oid)

        append_doctor_audit(
            s,
            now=now,
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="complete_plan",
            entity="plan",
            entity_id=plan.id,
        )
        append_event_log(
            s,
            now=now,
            actor_type="doctor",
            actor_id=doctor_id,
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="plan_completed",
            payload={
                "plan_id": str(plan.id),
                "cancelled_occurrences": cancelled_occurrences,
            },
        )
        await uow.commit()

    if dispatcher is not None:
        for oid in outbox_ids:
            await safe_dispatch(dispatcher.enqueue_deliver_outbox(oid), task_name="deliver_outbox")

    return PlanCompleteResult(status="completed", cancelled_occurrences=cancelled_occurrences)


__all__ = [
    "DEFAULT_PROTOCOLS_DIR",
    "CheckinDefRecord",
    "CreatePlanVersionCommand",
    "CreatePlanVersionResult",
    "ImportProtocolsResult",
    "MetricDefRecord",
    "PlanCompleteResult",
    "PlanItemRecord",
    "PlanVersionRecord",
    "TriageRuleRecord",
    "complete_plan",
    "create_plan_version",
    "create_plan_version_in_tx",
    "import_system_protocols",
    "list_plan_versions",
]
