from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from application.escalations.queries import EscalationRecord, resolve_linked_consultations
from application.pagination import (
    DEFAULT_PAGE_LIMIT,
    decode_keyset_cursor,
    encode_keyset_cursor,
    validate_page_limit,
)
from application.plans.queries import MetricDefRecord
from application.uow import UnitOfWorkFactory
from domain import errors, ids
from infrastructure.clock import Clock
from infrastructure.db import models as m

_MAX_METRIC_ENTRIES: int = 500
_DOSE_LOG_DAYS: int = 14
_DOSE_LOG_LIMIT: int = 100
_DOSE_LOG_STATUSES: tuple[str, ...] = ("taken", "skipped", "snoozed", "missed")


@dataclass(frozen=True, slots=True)
class CheckinAnswerItemRecord:
    question_id: str
    question_text: str
    answer_label: str


@dataclass(frozen=True, slots=True)
class CheckinBriefRecord:
    id: ids.CheckinResponseId
    checkin_def_id: ids.CheckinDefId
    submitted_at: datetime
    answer_count: int
    checkin_title: str = ""
    answers: tuple[CheckinAnswerItemRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class DoseLogEntryRecord:
    id: ids.OccurrenceId
    plan_item_title: str
    due_at: datetime
    status: str
    snooze_count: int = 0
    closed_at: datetime | None = None
    skip_reason: str | None = None


@dataclass(frozen=True, slots=True)
class MetricEntryRecord:
    id: ids.MetricEntryId
    metric_def_id: ids.MetricDefId
    metric_key: str
    value: float
    measured_at: datetime
    source: str


@dataclass(frozen=True, slots=True)
class TriageSessionRecord:
    id: ids.TriageSessionId
    patient_id: ids.PatientId
    plan_version_id: ids.PlanVersionId | None
    trigger: str
    inputs: dict[str, object]
    level: str
    rule_ids: tuple[str, ...]
    reason: str
    message_key: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TriagePageResult:
    items: tuple[TriageSessionRecord, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class PatientMetricsResult:
    definitions: tuple[MetricDefRecord, ...]
    entries: tuple[MetricEntryRecord, ...]


def _to_triage(r: m.TriageSession) -> TriageSessionRecord:
    pv = ids.PlanVersionId(r.plan_version_id) if r.plan_version_id is not None else None
    return TriageSessionRecord(
        ids.TriageSessionId(r.id),
        ids.PatientId(r.patient_id),
        pv,
        r.trigger,
        dict(r.inputs),
        r.level,
        tuple(r.rule_ids),
        r.reason,
        r.message_key,
        r.created_at,
    )


def _format_raw_answer(val: object) -> str:
    if isinstance(val, bool):
        return "Да" if val else "Нет"
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val)


def _format_question_answer(q: dict[str, object], val: object) -> str:
    qtype = q.get("type")
    if qtype == "choice" and isinstance(val, str):
        raw_opts = q.get("options")
        if isinstance(raw_opts, list):
            for opt in raw_opts:
                if isinstance(opt, dict) and opt.get("value") == val:
                    label = opt.get("label")
                    if isinstance(label, str):
                        return label
    return _format_raw_answer(val)


def _build_checkin_answers(
    cdef: m.CheckinDef | None,
    raw_answers: dict[str, object],
) -> tuple[CheckinAnswerItemRecord, ...]:
    items: list[CheckinAnswerItemRecord] = []
    seen: set[str] = set()
    if cdef is not None:
        for q in cdef.questions:
            qid = q.get("id")
            if not isinstance(qid, str) or qid not in raw_answers:
                continue
            val = raw_answers[qid]
            if val is None:
                continue
            raw_text = q.get("text")
            qtext = raw_text if isinstance(raw_text, str) and raw_text.strip() else qid
            items.append(CheckinAnswerItemRecord(qid, qtext, _format_question_answer(q, val)))
            seen.add(qid)
    for k, val in raw_answers.items():
        if k in seen or val is None:
            continue
        items.append(CheckinAnswerItemRecord(k, k, _format_raw_answer(val)))
    return tuple(items)


def _to_metric(r: m.MetricEntry) -> MetricEntryRecord:
    return MetricEntryRecord(
        ids.MetricEntryId(r.id),
        ids.MetricDefId(r.metric_def_id),
        r.metric_key,
        r.value,
        r.measured_at,
        r.source,
    )


async def load_patient_activity_and_counts(
    s: AsyncSession, *, doctor_id: ids.DoctorId, patient_id: UUID, display_name: str
) -> tuple[
    int,
    int,
    tuple[CheckinBriefRecord, ...],
    tuple[MetricEntryRecord, ...],
    tuple[TriageSessionRecord, ...],
    tuple[EscalationRecord, ...],
]:
    esc, cons = m.Escalation, m.Consultation
    chk, met, tri = m.CheckinResponse, m.MetricEntry, m.TriageSession
    open_esc = int(
        await s.scalar(
            select(func.count(esc.id)).where(
                esc.doctor_id == doctor_id,
                esc.patient_id == patient_id,
                esc.status.in_(("open", "ack")),
            )
        )
        or 0
    )
    open_cons = int(
        await s.scalar(
            select(func.count(cons.id)).where(
                cons.doctor_id == doctor_id, cons.patient_id == patient_id, cons.status != "closed"
            )
        )
        or 0
    )
    esc_q = (
        select(esc)
        .where(
            esc.doctor_id == doctor_id,
            esc.patient_id == patient_id,
            esc.status.in_(("open", "ack")),
        )
        .order_by(esc.created_at.desc(), esc.id.desc())
        .limit(20)
    )
    chk_q = (
        select(chk)
        .where(chk.patient_id == patient_id)
        .order_by(chk.submitted_at.desc(), chk.id.desc())
        .limit(10)
    )
    met_q = (
        select(met)
        .where(met.patient_id == patient_id)
        .order_by(met.measured_at.desc(), met.id.desc())
        .limit(20)
    )
    tri_q = (
        select(tri)
        .where(tri.patient_id == patient_id)
        .order_by(tri.created_at.desc(), tri.id.desc())
        .limit(10)
    )
    chk_rows = (await s.scalars(chk_q)).all()
    cdefs_by_id: dict[UUID, m.CheckinDef] = {}
    if chk_rows:
        cdef_ids = list({r.checkin_def_id for r in chk_rows})
        cdef_rows = (
            await s.scalars(select(m.CheckinDef).where(m.CheckinDef.id.in_(cdef_ids)))
        ).all()
        cdefs_by_id = {c.id: c for c in cdef_rows}
    checkins = tuple(
        CheckinBriefRecord(
            ids.CheckinResponseId(r.id),
            ids.CheckinDefId(r.checkin_def_id),
            r.submitted_at,
            len(r.answers),
            cdefs_by_id[r.checkin_def_id].title if r.checkin_def_id in cdefs_by_id else "",
            _build_checkin_answers(cdefs_by_id.get(r.checkin_def_id), r.answers),
        )
        for r in chk_rows
    )
    metrics = tuple(_to_metric(r) for r in (await s.scalars(met_q)).all())
    triages = tuple(_to_triage(r) for r in (await s.scalars(tri_q)).all())
    esc_rows = (await s.scalars(esc_q)).all()
    linked_map = await resolve_linked_consultations(s, doctor_id=doctor_id, escalations=esc_rows)
    escalations = tuple(
        EscalationRecord(
            ids.EscalationId(e.id),
            ids.PatientId(e.patient_id),
            display_name,
            e.reason,
            e.level,
            dict(e.context),
            e.status,
            e.created_at,
            e.acked_at,
            e.closed_at,
            linked_map.get(e.id),
        )
        for e in esc_rows
    )
    return open_esc, open_cons, checkins, metrics, triages, escalations


async def load_patient_dose_log(
    s: AsyncSession,
    *,
    patient_id: UUID,
    pseudo_id: UUID,
    now: datetime,
) -> tuple[DoseLogEntryRecord, ...]:
    since = now - timedelta(days=_DOSE_LOG_DAYS)
    ro, pi, ev = m.ReminderOccurrence, m.PlanItem, m.EventLog
    occ_q = (
        select(ro, pi.title)
        .join(pi, ro.plan_item_id == pi.id)
        .where(
            ro.patient_id == patient_id,
            ro.due_at >= since,
            ro.status.in_(_DOSE_LOG_STATUSES),
        )
        .order_by(ro.due_at.desc(), ro.id.desc())
        .limit(_DOSE_LOG_LIMIT)
    )
    occ_rows = (await s.execute(occ_q)).all()
    if not occ_rows:
        return ()

    skip_reasons: dict[str, str] = {}
    has_skipped = any(occ.status == "skipped" for occ, _ in occ_rows)
    if has_skipped:
        ev_q = (
            select(ev.payload)
            .where(ev.patient_pseudo_id == pseudo_id, ev.type == "skip_reason_recorded")
            .order_by(ev.at.desc(), ev.id.desc())
            .limit(200)
        )
        for payload in (await s.scalars(ev_q)).all():
            occ_key, reason = payload.get("occurrence_id"), payload.get("reason")
            if isinstance(occ_key, str) and isinstance(reason, str):
                skip_reasons.setdefault(occ_key, reason)

    return tuple(
        DoseLogEntryRecord(
            id=ids.OccurrenceId(occ.id),
            plan_item_title=title,
            due_at=occ.due_at,
            status=occ.status,
            snooze_count=occ.snooze_count,
            closed_at=occ.closed_at,
            skip_reason=skip_reasons.get(str(occ.id)) if occ.status == "skipped" else None,
        )
        for occ, title in occ_rows
    )


async def list_patient_triage(
    uow_factory: UnitOfWorkFactory,
    *,
    doctor_id: ids.DoctorId,
    patient_id: ids.PatientId,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> TriagePageResult:
    page_limit = validate_page_limit(limit)
    cur = decode_keyset_cursor(cursor) if cursor is not None else None
    ts = m.TriageSession
    async with uow_factory() as uow:
        exists = await uow.session.scalar(
            select(m.Patient.id).where(m.Patient.id == patient_id, m.Patient.doctor_id == doctor_id)
        )
        if exists is None:
            raise errors.NotFoundError("Patient not found.")
        stmt = select(ts).where(ts.patient_id == patient_id)
        if cur is not None:
            stmt = stmt.where(
                or_(
                    ts.created_at < cur.created_at,
                    and_(ts.created_at == cur.created_at, ts.id < cur.id),
                )
            )
        rows = (
            await uow.session.scalars(
                stmt.order_by(ts.created_at.desc(), ts.id.desc()).limit(page_limit + 1)
            )
        ).all()
        has_more = len(rows) > page_limit
        items = tuple(_to_triage(r) for r in rows[:page_limit])
        next_cursor = encode_keyset_cursor(items[-1].created_at, items[-1].id) if has_more else None
        return TriagePageResult(items=items, next_cursor=next_cursor)


async def list_patient_metrics(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    patient_id: ids.PatientId,
    metric_key: str | None = None,
    days: int = 30,
) -> PatientMetricsResult:
    if isinstance(days, bool) or days < 1 or days > 365:
        raise errors.ValidationError("days must be an integer between 1 and 365.")
    clean_key = metric_key.strip() if metric_key is not None else ""
    since = clock.now() - timedelta(days=days)
    async with uow_factory() as uow:
        s = uow.session
        exists = await s.scalar(
            select(m.Patient.id).where(m.Patient.id == patient_id, m.Patient.doctor_id == doctor_id)
        )
        if exists is None:
            raise errors.NotFoundError("Patient not found.")
        plan = await s.scalar(
            select(m.Plan)
            .where(m.Plan.patient_id == patient_id, m.Plan.status.in_(("active", "paused")))
            .order_by(m.Plan.created_at.desc())
            .limit(1)
        )
        if plan is None:
            plan = await s.scalar(
                select(m.Plan)
                .where(m.Plan.patient_id == patient_id, m.Plan.status == "completed")
                .order_by(m.Plan.updated_at.desc(), m.Plan.created_at.desc())
                .limit(1)
            )
        defs: tuple[MetricDefRecord, ...] = ()
        if plan is not None and plan.current_version_id is not None:
            md = m.MetricDef
            def_q = (
                select(md)
                .where(md.plan_version_id == plan.current_version_id)
                .order_by(md.key.asc(), md.id.asc())
            )
            defs = tuple(
                MetricDefRecord(
                    ids.MetricDefId(r.id),
                    r.key,
                    r.title,
                    r.unit,
                    r.min_value,
                    r.max_value,
                    dict(r.schedule) if r.schedule is not None else None,
                )
                for r in (await s.scalars(def_q)).all()
            )
        me = m.MetricEntry
        entry_stmt = select(me).where(me.patient_id == patient_id, me.measured_at >= since)
        if clean_key:
            entry_stmt = entry_stmt.where(me.metric_key == clean_key)
        entry_q = entry_stmt.order_by(me.measured_at.desc(), me.id.desc()).limit(
            _MAX_METRIC_ENTRIES
        )
        return PatientMetricsResult(
            defs, tuple(_to_metric(r) for r in (await s.scalars(entry_q)).all())
        )


__all__ = [
    "CheckinAnswerItemRecord",
    "CheckinBriefRecord",
    "DoseLogEntryRecord",
    "MetricEntryRecord",
    "PatientMetricsResult",
    "TriagePageResult",
    "TriageSessionRecord",
    "list_patient_metrics",
    "list_patient_triage",
    "load_patient_dose_log",
]
