from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from application.escalations.service import ack_escalation, close_escalation
from application.pagination import (
    DEFAULT_PAGE_LIMIT,
    decode_keyset_cursor,
    encode_keyset_cursor,
    validate_page_limit,
)
from application.uow import UnitOfWorkFactory
from domain.errors import NotFoundError, ValidationError
from domain.ids import ConsultationId, DoctorId, EscalationId, PatientId
from infrastructure.clock import Clock
from infrastructure.db.models import Consultation, Escalation, Patient

_VALID_STATUSES: frozenset[str] = frozenset({"open", "ack", "closed"})
_VALID_REASONS: frozenset[str] = frozenset(
    {"miss_streak", "low_rate", "red_flag", "unreachable", "sla", "delivery_dead"}
)


@dataclass(frozen=True, slots=True)
class EscalationRecord:
    id: EscalationId
    patient_id: PatientId
    patient_display_name: str | None
    reason: str
    level: str
    context: dict[str, object]
    status: str
    created_at: datetime
    acked_at: datetime | None
    closed_at: datetime | None
    linked_consultation_id: ConsultationId | None = None


@dataclass(frozen=True, slots=True)
class EscalationPageResult:
    items: tuple[EscalationRecord, ...]
    next_cursor: str | None


def _parse_uuid(raw: object) -> UUID | None:
    if isinstance(raw, UUID):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        return UUID(raw)
    except ValueError:
        return None


async def resolve_linked_consultations(
    session: AsyncSession,
    *,
    doctor_id: DoctorId,
    escalations: Sequence[Escalation],
) -> dict[UUID, ConsultationId | None]:
    """Пакетно сопоставляет эскалации и наиболее подходящие консультации пациентов."""
    if not escalations:
        return {}
    patient_ids = list({e.patient_id for e in escalations})
    rows = (
        await session.execute(
            select(
                Consultation.id,
                Consultation.patient_id,
                Consultation.status,
                Consultation.triage_session_id,
            )
            .where(
                Consultation.doctor_id == doctor_id,
                Consultation.patient_id.in_(patient_ids),
            )
            .order_by(Consultation.created_at.desc(), Consultation.id.desc())
        )
    ).all()

    by_id: dict[tuple[UUID, UUID], ConsultationId] = {}
    by_triage_open: dict[tuple[UUID, UUID], ConsultationId] = {}
    by_triage_any: dict[tuple[UUID, UUID], ConsultationId] = {}
    by_patient_open: dict[UUID, ConsultationId] = {}
    by_patient_any: dict[UUID, ConsultationId] = {}

    for cid_raw, pid, status, ts_id in rows:
        cid = ConsultationId(cid_raw)
        is_open = status != "closed"
        by_id[(cid_raw, pid)] = cid
        if ts_id is not None:
            by_triage_any.setdefault((ts_id, pid), cid)
            if is_open:
                by_triage_open.setdefault((ts_id, pid), cid)
        by_patient_any.setdefault(pid, cid)
        if is_open:
            by_patient_open.setdefault(pid, cid)

    resolved: dict[UUID, ConsultationId | None] = {}
    for esc in escalations:
        ctx = esc.context if isinstance(esc.context, dict) else {}
        ctx_cid = _parse_uuid(ctx.get("consultation_id"))
        if ctx_cid is not None and (ctx_cid, esc.patient_id) in by_id:
            resolved[esc.id] = by_id[(ctx_cid, esc.patient_id)]
            continue
        ctx_ts = _parse_uuid(ctx.get("triage_session_id"))
        if ctx_ts is not None:
            matched_ts = by_triage_open.get((ctx_ts, esc.patient_id)) or by_triage_any.get(
                (ctx_ts, esc.patient_id)
            )
            if matched_ts is not None:
                resolved[esc.id] = matched_ts
                continue
        resolved[esc.id] = by_patient_open.get(esc.patient_id) or by_patient_any.get(esc.patient_id)
    return resolved


def _to_escalation_record(
    row: Escalation,
    display_name: str | None,
    linked_consultation_id: ConsultationId | None = None,
) -> EscalationRecord:
    return EscalationRecord(
        EscalationId(row.id),
        PatientId(row.patient_id),
        display_name,
        row.reason,
        row.level,
        dict(row.context),
        row.status,
        row.created_at,
        row.acked_at,
        row.closed_at,
        linked_consultation_id,
    )


async def list_escalations(
    uow_factory: UnitOfWorkFactory,
    *,
    doctor_id: DoctorId,
    status: str | None = None,
    reason: str | None = None,
    patient_id: PatientId | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> EscalationPageResult:
    page_limit = validate_page_limit(limit)
    if status is not None and status not in _VALID_STATUSES:
        raise ValidationError(f"Unsupported escalation status: {status!r}.")
    if reason is not None and reason not in _VALID_REASONS:
        raise ValidationError(f"Unsupported escalation reason: {reason!r}.")
    cur = decode_keyset_cursor(cursor) if cursor is not None else None

    stmt = (
        select(Escalation, Patient.display_name)
        .join(Patient, Escalation.patient_id == Patient.id)
        .where(Escalation.doctor_id == doctor_id)
    )
    if status is not None:
        stmt = stmt.where(Escalation.status == status)
    if reason is not None:
        stmt = stmt.where(Escalation.reason == reason)
    if patient_id is not None:
        stmt = stmt.where(Escalation.patient_id == patient_id)
    if cur is not None:
        stmt = stmt.where(
            or_(
                Escalation.created_at < cur.created_at,
                and_(Escalation.created_at == cur.created_at, Escalation.id < cur.id),
            )
        )
    stmt = stmt.order_by(Escalation.created_at.desc(), Escalation.id.desc()).limit(page_limit + 1)

    async with uow_factory() as uow:
        rows = (await uow.session.execute(stmt)).all()
        has_more = len(rows) > page_limit
        page = rows[:page_limit]
        linked_map = await resolve_linked_consultations(
            uow.session, doctor_id=doctor_id, escalations=[e for e, _ in page]
        )
        items = tuple(_to_escalation_record(e, name, linked_map.get(e.id)) for e, name in page)
        next_cursor = encode_keyset_cursor(items[-1].created_at, items[-1].id) if has_more else None
        return EscalationPageResult(items=items, next_cursor=next_cursor)


async def _load_escalation_for_doctor(
    uow_factory: UnitOfWorkFactory,
    *,
    escalation_id: EscalationId,
    doctor_id: DoctorId,
) -> EscalationRecord:
    async with uow_factory() as uow:
        row = (
            await uow.session.execute(
                select(Escalation, Patient.display_name)
                .join(Patient, Escalation.patient_id == Patient.id)
                .where(Escalation.id == escalation_id, Escalation.doctor_id == doctor_id)
            )
        ).first()
        if row is None:
            raise NotFoundError("Escalation not found.")
        linked_map = await resolve_linked_consultations(
            uow.session, doctor_id=doctor_id, escalations=[row[0]]
        )
        return _to_escalation_record(row[0], row[1], linked_map.get(row[0].id))


async def ack_and_load_escalation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    escalation_id: EscalationId,
    doctor_id: DoctorId,
) -> EscalationRecord:
    await ack_escalation(uow_factory, clock, escalation_id=escalation_id, doctor_id=doctor_id)
    return await _load_escalation_for_doctor(
        uow_factory, escalation_id=escalation_id, doctor_id=doctor_id
    )


async def close_and_load_escalation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    escalation_id: EscalationId,
    doctor_id: DoctorId,
) -> EscalationRecord:
    await close_escalation(uow_factory, clock, escalation_id=escalation_id, doctor_id=doctor_id)
    return await _load_escalation_for_doctor(
        uow_factory, escalation_id=escalation_id, doctor_id=doctor_id
    )


__all__ = [
    "EscalationPageResult",
    "EscalationRecord",
    "ack_and_load_escalation",
    "close_and_load_escalation",
    "list_escalations",
    "resolve_linked_consultations",
]
