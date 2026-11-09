from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import or_, select

from application.uow import UnitOfWorkFactory
from domain.errors import NotFoundError, ProtocolValidationError
from domain.ids import (
    CheckinDefId,
    DoctorId,
    MetricDefId,
    PatientId,
    PlanId,
    PlanItemId,
    PlanVersionId,
    ProtocolTemplateId,
    TriageRuleId,
)
from domain.protocol.schema import ProtocolSpec
from infrastructure.db.models import (
    CheckinDef,
    MetricDef,
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ProtocolTemplate,
    TriageRule,
)


@dataclass(frozen=True, slots=True)
class PlanItemRecord:
    id: PlanItemId
    kind: str
    title: str
    instructions: str
    schedule: dict[str, object]
    window_minutes: int
    remind_policy: dict[str, object]
    escalation_policy: dict[str, object]


@dataclass(frozen=True, slots=True)
class CheckinDefRecord:
    id: CheckinDefId
    slug: str
    title: str
    schedule: dict[str, object]
    questions: list[dict[str, object]]


@dataclass(frozen=True, slots=True)
class MetricDefRecord:
    id: MetricDefId
    key: str
    title: str
    unit: str
    min_value: float
    max_value: float
    schedule: dict[str, object] | None


@dataclass(frozen=True, slots=True)
class TriageRuleRecord:
    id: TriageRuleId
    rule_code: str
    priority: int
    condition: dict[str, object]
    level: str
    message_key: str
    is_red_flag: bool


@dataclass(frozen=True, slots=True)
class PlanVersionRecord:
    id: PlanVersionId
    plan_id: PlanId
    number: int
    author_doctor_id: DoctorId
    change_note: str
    triage_default_level: str
    items: tuple[PlanItemRecord, ...]
    checkins: tuple[CheckinDefRecord, ...]
    metrics: tuple[MetricDefRecord, ...]
    triage_rules: tuple[TriageRuleRecord, ...]
    faq: tuple[dict[str, object], ...]
    educational_cards: tuple[dict[str, object], ...]
    red_flag_keywords: tuple[str, ...]
    created_at: datetime


async def list_plan_versions(
    uow_factory: UnitOfWorkFactory,
    *,
    doctor_id: DoctorId,
    patient_id: PatientId,
) -> tuple[PlanVersionRecord, ...]:
    """Возвращает историю версий плана пациента без N+1 запросов при проверке владельца."""
    async with uow_factory() as uow:
        s = uow.session
        patient = await s.scalar(
            select(Patient).where(Patient.id == patient_id, Patient.doctor_id == doctor_id)
        )
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.deleted_at is not None:
            return ()

        plan_id = await s.scalar(
            select(Plan.id)
            .where(Plan.patient_id == patient_id)
            .order_by(Plan.created_at.desc())
            .limit(1)
        )
        if plan_id is None:
            return ()

        versions = (
            await s.scalars(
                select(PlanVersion)
                .where(PlanVersion.plan_id == plan_id)
                .order_by(PlanVersion.number.desc())
            )
        ).all()
        if not versions:
            return ()

        ver_ids = [v.id for v in versions]
        items_by_ver: dict[UUID, list[PlanItemRecord]] = defaultdict(list)
        for row in (
            await s.scalars(
                select(PlanItem)
                .where(PlanItem.plan_version_id.in_(ver_ids))
                .order_by(PlanItem.title.asc(), PlanItem.id.asc())
            )
        ).all():
            items_by_ver[row.plan_version_id].append(
                PlanItemRecord(
                    id=PlanItemId(row.id),
                    kind=row.kind,
                    title=row.title,
                    instructions=row.instructions,
                    schedule=dict(row.schedule),
                    window_minutes=row.window_minutes,
                    remind_policy=dict(row.remind_policy),
                    escalation_policy=dict(row.escalation_policy),
                )
            )

        checkins_by_ver: dict[UUID, list[CheckinDefRecord]] = defaultdict(list)
        for c_row in (
            await s.scalars(
                select(CheckinDef)
                .where(CheckinDef.plan_version_id.in_(ver_ids))
                .order_by(CheckinDef.slug.asc(), CheckinDef.id.asc())
            )
        ).all():
            checkins_by_ver[c_row.plan_version_id].append(
                CheckinDefRecord(
                    id=CheckinDefId(c_row.id),
                    slug=c_row.slug,
                    title=c_row.title,
                    schedule=dict(c_row.schedule),
                    questions=[dict(q) for q in c_row.questions],
                )
            )

        metrics_by_ver: dict[UUID, list[MetricDefRecord]] = defaultdict(list)
        for m_row in (
            await s.scalars(
                select(MetricDef)
                .where(MetricDef.plan_version_id.in_(ver_ids))
                .order_by(MetricDef.key.asc(), MetricDef.id.asc())
            )
        ).all():
            metrics_by_ver[m_row.plan_version_id].append(
                MetricDefRecord(
                    id=MetricDefId(m_row.id),
                    key=m_row.key,
                    title=m_row.title,
                    unit=m_row.unit,
                    min_value=m_row.min_value,
                    max_value=m_row.max_value,
                    schedule=dict(m_row.schedule) if m_row.schedule is not None else None,
                )
            )

        rules_by_ver: dict[UUID, list[TriageRuleRecord]] = defaultdict(list)
        for r_row in (
            await s.scalars(
                select(TriageRule)
                .where(TriageRule.plan_version_id.in_(ver_ids))
                .order_by(TriageRule.priority.asc(), TriageRule.rule_code.asc())
            )
        ).all():
            rules_by_ver[r_row.plan_version_id].append(
                TriageRuleRecord(
                    id=TriageRuleId(r_row.id),
                    rule_code=r_row.rule_code,
                    priority=r_row.priority,
                    condition=dict(r_row.condition),
                    level=r_row.level,
                    message_key=r_row.message_key,
                    is_red_flag=r_row.is_red_flag,
                )
            )

        return tuple(
            PlanVersionRecord(
                id=PlanVersionId(v.id),
                plan_id=PlanId(v.plan_id),
                number=v.number,
                author_doctor_id=DoctorId(v.author_doctor_id),
                change_note=v.change_note,
                triage_default_level=v.triage_default_level,
                items=tuple(items_by_ver[v.id]),
                checkins=tuple(checkins_by_ver[v.id]),
                metrics=tuple(metrics_by_ver[v.id]),
                triage_rules=tuple(rules_by_ver[v.id]),
                faq=tuple(dict(f) for f in v.faq_json),
                educational_cards=tuple(dict(c) for c in v.educational_cards_json),
                red_flag_keywords=tuple(v.red_flag_keywords),
                created_at=v.created_at,
            )
            for v in versions
        )


@dataclass(frozen=True, slots=True)
class ProtocolTemplateSummaryRecord:
    id: ProtocolTemplateId
    slug: str
    title: str
    specialty: str
    version: str
    is_system: bool
    is_illustrative: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ProtocolTemplateDetailRecord:
    id: ProtocolTemplateId
    slug: str
    title: str
    specialty: str
    version: str
    is_system: bool
    is_illustrative: bool
    created_at: datetime
    body: ProtocolSpec


async def list_protocol_templates(
    uow_factory: UnitOfWorkFactory,
    *,
    doctor_id: DoctorId,
) -> tuple[ProtocolTemplateSummaryRecord, ...]:
    """Возвращает системные и собственные шаблоны протоколов врача."""
    owner_filter = or_(
        ProtocolTemplate.is_system.is_(True),
        ProtocolTemplate.doctor_id == doctor_id,
    )
    async with uow_factory() as uow:
        rows = (
            await uow.session.scalars(
                select(ProtocolTemplate)
                .where(owner_filter)
                .order_by(
                    ProtocolTemplate.is_system.desc(),
                    ProtocolTemplate.title.asc(),
                    ProtocolTemplate.version.desc(),
                    ProtocolTemplate.id.asc(),
                )
            )
        ).all()
        return tuple(
            ProtocolTemplateSummaryRecord(
                id=ProtocolTemplateId(row.id),
                slug=row.slug,
                title=row.title,
                specialty=row.specialty,
                version=row.version,
                is_system=row.is_system,
                is_illustrative=row.is_illustrative,
                created_at=row.created_at,
            )
            for row in rows
        )


async def get_protocol_template(
    uow_factory: UnitOfWorkFactory,
    *,
    doctor_id: DoctorId,
    template_id: ProtocolTemplateId,
) -> ProtocolTemplateDetailRecord:
    owner_filter = or_(
        ProtocolTemplate.is_system.is_(True),
        ProtocolTemplate.doctor_id == doctor_id,
    )
    async with uow_factory() as uow:
        row = await uow.session.scalar(
            select(ProtocolTemplate).where(ProtocolTemplate.id == template_id, owner_filter)
        )
        if row is None:
            raise NotFoundError("Protocol template not found.")
        try:
            body = ProtocolSpec.model_validate(row.body)
        except PydanticValidationError as exc:
            raise ProtocolValidationError("Stored protocol template body is invalid.") from exc
        return ProtocolTemplateDetailRecord(
            id=ProtocolTemplateId(row.id),
            slug=row.slug,
            title=row.title,
            specialty=row.specialty,
            version=row.version,
            is_system=row.is_system,
            is_illustrative=row.is_illustrative,
            created_at=row.created_at,
            body=body,
        )


__all__ = [
    "CheckinDefRecord",
    "MetricDefRecord",
    "PlanItemRecord",
    "PlanVersionRecord",
    "ProtocolTemplateDetailRecord",
    "ProtocolTemplateSummaryRecord",
    "TriageRuleRecord",
    "get_protocol_template",
    "list_plan_versions",
    "list_protocol_templates",
]
