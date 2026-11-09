from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, or_, select

from application.audit import append_doctor_audit
from application.consultations.service import (
    ConsultationOutcome,
    add_doctor_reply,
    close_consultation,
    open_doctor_consultation,
)
from application.llm.artifacts import LlmArtifactRecord
from application.pagination import (
    DEFAULT_PAGE_LIMIT,
    decode_keyset_cursor,
    encode_keyset_cursor,
    validate_page_limit,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain import errors, ids
from infrastructure.clock import Clock
from infrastructure.db import models as m

_VALID_STATUSES: frozenset[str] = frozenset({"open", "queued", "in_progress", "answered", "closed"})


@dataclass(frozen=True, slots=True)
class ConsultationAttachmentMetaRecord:
    id: ids.ConsultationAttachmentId
    mime_type: str
    size_bytes: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ConsultationMessageRecord:
    id: ids.ConsultationMessageId
    consultation_id: ids.ConsultationId
    author: str
    body: str
    attachments: tuple[ConsultationAttachmentMetaRecord, ...]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ConsultationSummaryRecord:
    id: ids.ConsultationId
    patient_id: ids.PatientId
    patient_display_name: str | None
    status: str
    source: str
    triage_session_id: ids.TriageSessionId | None
    outcome: str | None
    first_response_at: datetime | None
    sla_deadline_at: datetime | None
    created_at: datetime
    closed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ConsultationPageResult:
    items: tuple[ConsultationSummaryRecord, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ConsultationDetailRecord:
    consultation: ConsultationSummaryRecord
    messages: tuple[ConsultationMessageRecord, ...]
    latest_draft: LlmArtifactRecord | None


def _to_summary(row: m.Consultation, display_name: str | None) -> ConsultationSummaryRecord:
    tid = ids.TriageSessionId(row.triage_session_id) if row.triage_session_id is not None else None
    return ConsultationSummaryRecord(
        ids.ConsultationId(row.id),
        ids.PatientId(row.patient_id),
        display_name,
        row.status,
        row.source,
        tid,
        row.outcome,
        row.first_response_at,
        row.sla_deadline_at,
        row.created_at,
        row.closed_at,
    )


def _to_artifact(row: m.LlmArtifact) -> LlmArtifactRecord:
    return LlmArtifactRecord(
        ids.LlmArtifactId(row.id),
        row.role,
        row.status,
        row.content,
        row.prompt_version,
        row.provider,
        row.validator_passed,
        row.created_at,
    )


async def list_consultations(
    uow_factory: UnitOfWorkFactory,
    *,
    doctor_id: ids.DoctorId,
    patient_id: ids.PatientId | None = None,
    status: str | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> ConsultationPageResult:
    page_limit = validate_page_limit(limit)
    if status is not None and status not in _VALID_STATUSES:
        raise errors.ValidationError(f"Unsupported consultation status: {status!r}.")
    cur = decode_keyset_cursor(cursor) if cursor is not None else None
    c, p = m.Consultation, m.Patient
    stmt = select(c, p.display_name).join(p, c.patient_id == p.id).where(c.doctor_id == doctor_id)
    if patient_id is not None:
        stmt = stmt.where(c.patient_id == patient_id)
    if status == "open":
        stmt = stmt.where(c.status != "closed")
    elif status is not None:
        stmt = stmt.where(c.status == status)
    if cur is not None:
        stmt = stmt.where(
            or_(c.created_at < cur.created_at, and_(c.created_at == cur.created_at, c.id < cur.id))
        )
    stmt = stmt.order_by(c.created_at.desc(), c.id.desc()).limit(page_limit + 1)
    async with uow_factory() as uow:
        rows = (await uow.session.execute(stmt)).all()
        has_more = len(rows) > page_limit
        items = tuple(_to_summary(cons, name) for cons, name in rows[:page_limit])
        next_cursor = encode_keyset_cursor(items[-1].created_at, items[-1].id) if has_more else None
        return ConsultationPageResult(items=items, next_cursor=next_cursor)


async def get_consultation_detail(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    consultation_id: ids.ConsultationId,
    poll: bool = False,
) -> ConsultationDetailRecord:
    """Загружает карточку консультации, сообщения, вложения, черновик и пишет аудит."""
    c, p, cm, ca, la = (
        m.Consultation,
        m.Patient,
        m.ConsultationMessage,
        m.ConsultationAttachment,
        m.LlmArtifact,
    )
    async with uow_factory() as uow:
        s = uow.session
        row = (
            await s.execute(
                select(c, p.display_name)
                .join(p, c.patient_id == p.id)
                .where(c.id == consultation_id, c.doctor_id == doctor_id)
            )
        ).first()
        if row is None:
            raise errors.NotFoundError("Consultation not found.")
        cons, display_name = row
        summary = _to_summary(cons, display_name)
        msgs = (
            await s.scalars(
                select(cm)
                .where(cm.consultation_id == cons.id)
                .order_by(cm.created_at.asc(), cm.id.asc())
            )
        ).all()
        att_by_msg: dict[UUID, list[ConsultationAttachmentMetaRecord]] = defaultdict(list)
        if msgs:
            atts = (
                await s.scalars(
                    select(ca)
                    .where(ca.message_id.in_([msg.id for msg in msgs]))
                    .order_by(ca.created_at.asc(), ca.id.asc())
                )
            ).all()
            for a in atts:
                att_by_msg[a.message_id].append(
                    ConsultationAttachmentMetaRecord(
                        ids.ConsultationAttachmentId(a.id), a.mime_type, a.size_bytes, a.created_at
                    )
                )
        msg_records = tuple(
            ConsultationMessageRecord(
                ids.ConsultationMessageId(msg.id),
                ids.ConsultationId(msg.consultation_id),
                msg.author,
                msg.body,
                tuple(att_by_msg[msg.id]),
                msg.created_at,
            )
            for msg in msgs
        )
        draft_row = await s.scalar(
            select(la)
            .where(la.consultation_id == cons.id, la.doctor_id == doctor_id, la.role == "L3_draft")
            .order_by(la.created_at.desc(), la.id.desc())
            .limit(1)
        )
        latest_draft = _to_artifact(draft_row) if draft_row is not None else None
        if not poll:
            append_doctor_audit(
                s,
                now=clock.now(),
                doctor_id=doctor_id,
                actor_kind="doctor",
                action="view_consultation",
                entity="consultation",
                entity_id=cons.id,
            )
            await uow.commit()
        return ConsultationDetailRecord(summary, msg_records, latest_draft)


async def reply_and_load_message(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    consultation_id: ids.ConsultationId,
    body: str,
    dispatcher: TaskDispatcher | None = None,
) -> ConsultationMessageRecord:
    res = await add_doctor_reply(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        consultation_id=consultation_id,
        body=body,
        dispatcher=dispatcher,
    )
    async with uow_factory() as uow:
        msg = await uow.session.get(m.ConsultationMessage, res.message_id)
        if msg is None:
            raise errors.NotFoundError("Consultation message not found.")
        return ConsultationMessageRecord(
            ids.ConsultationMessageId(msg.id),
            ids.ConsultationId(msg.consultation_id),
            msg.author,
            msg.body,
            (),
            msg.created_at,
        )


async def close_and_load_consultation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    consultation_id: ids.ConsultationId,
    outcome: ConsultationOutcome,
    closing_note: str | None = None,
    dispatcher: TaskDispatcher | None = None,
) -> ConsultationSummaryRecord:
    await close_consultation(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        consultation_id=consultation_id,
        outcome=outcome,
        closing_note=closing_note,
        dispatcher=dispatcher,
    )
    c, p = m.Consultation, m.Patient
    async with uow_factory() as uow:
        row = (
            await uow.session.execute(
                select(c, p.display_name)
                .join(p, c.patient_id == p.id)
                .where(c.id == consultation_id, c.doctor_id == doctor_id)
            )
        ).first()
        if row is None:
            raise errors.NotFoundError("Consultation not found.")
        return _to_summary(row[0], row[1])


async def open_and_load_doctor_consultation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    patient_id: ids.PatientId,
    body: str | None = None,
    escalation_id: ids.EscalationId | None = None,
    dispatcher: TaskDispatcher | None = None,
) -> ConsultationSummaryRecord:
    res = await open_doctor_consultation(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        patient_id=patient_id,
        body=body,
        escalation_id=escalation_id,
        dispatcher=dispatcher,
    )
    c, p = m.Consultation, m.Patient
    async with uow_factory() as uow:
        row = (
            await uow.session.execute(
                select(c, p.display_name)
                .join(p, c.patient_id == p.id)
                .where(c.id == res.consultation_id, c.doctor_id == doctor_id)
            )
        ).first()
        if row is None:
            raise errors.NotFoundError("Consultation not found.")
        return _to_summary(row[0], row[1])


__all__ = [
    "ConsultationAttachmentMetaRecord",
    "ConsultationDetailRecord",
    "ConsultationMessageRecord",
    "ConsultationPageResult",
    "ConsultationSummaryRecord",
    "close_and_load_consultation",
    "get_consultation_detail",
    "list_consultations",
    "open_and_load_doctor_consultation",
    "reply_and_load_message",
]
