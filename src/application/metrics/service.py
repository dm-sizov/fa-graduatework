from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import append_doctor_audit
from application.uow import UnitOfWorkFactory
from domain import ids
from domain.errors import NotFoundError, ValidationError
from domain.metrics import calculator as calc
from infrastructure.clock import Clock
from infrastructure.db import models as m
from infrastructure.logging import get_logger

logger = get_logger(__name__)

CSV_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r", "\n")
CSV_HEADERS: tuple[str, ...] = (
    "patient_pseudo_id",
    "patient_status",
    "period_days",
    "taken",
    "skipped",
    "missed",
    "adherence_rate",
    "on_time_rate",
    "triage_ok",
    "triage_watch",
    "triage_contact_doctor",
    "triage_urgent",
    "consultations_total",
    "consultations_remote_resolved",
    "escalations_total",
)


@dataclass(frozen=True, slots=True)
class DailyAdherencePoint:
    date: str
    taken: int
    skipped: int
    missed: int
    adherence_rate: float | None


@dataclass(frozen=True, slots=True)
class DoctorOverviewReport:
    overview: calc.OverviewMetrics
    open_escalations: int
    open_consultations: int
    escalations_by_reason: dict[str, int]
    daily_series: tuple[DailyAdherencePoint, ...]


@dataclass(frozen=True, slots=True)
class TriageBrief:
    triage_session_id: ids.TriageSessionId
    trigger: str
    level: str
    reason: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MetricBrief:
    metric_entry_id: ids.MetricEntryId
    metric_key: str
    value: float
    measured_at: datetime
    source: str


@dataclass(frozen=True, slots=True)
class CheckinBrief:
    checkin_response_id: ids.CheckinResponseId
    checkin_def_id: ids.CheckinDefId
    submitted_at: datetime
    answer_count: int


@dataclass(frozen=True, slots=True)
class PatientSummaryReport:
    patient_id: ids.PatientId
    patient_pseudo_id: ids.PatientPseudoId
    status: str
    period_days: int
    taken: int
    skipped: int
    missed: int
    adherence_rate: float | None
    open_escalations: int
    open_consultations: int
    recent_triage: tuple[TriageBrief, ...]
    recent_metrics: tuple[MetricBrief, ...]
    recent_checkins: tuple[CheckinBrief, ...]


@dataclass(slots=True)
class _CsvStats:
    taken: int = 0
    skipped: int = 0
    missed: int = 0
    taken_on_time: int = 0
    triage_ok: int = 0
    triage_watch: int = 0
    triage_contact_doctor: int = 0
    triage_urgent: int = 0
    consultations_total: int = 0
    consultations_remote_resolved: int = 0
    escalations_total: int = 0


def neutralize_csv_cell(value: str) -> str:
    """Нейтрализует формулы CSV/Excel, предваряя опасные префиксы апострофом."""
    if value and (
        value.startswith(CSV_FORMULA_PREFIXES) or value.lstrip(" ").startswith(CSV_FORMULA_PREFIXES)
    ):
        return f"'{value}"
    return value


def _validate_days(days: int) -> int:
    if isinstance(days, bool) or days < 1 or days > 365:
        logger.warning("metrics_invalid_days", days=days)
        raise ValidationError("days must be an integer between 1 and 365.")
    return days


def _csv_row(pseudo_id: UUID, status: str, period_days: int, st: _CsvStats) -> list[str]:
    adh = calc.compute_adherence_rate(taken=st.taken, skipped=st.skipped, missed=st.missed)
    tot = st.taken + st.skipped + st.missed
    on_time = calc.compute_on_time_rate(taken_on_time=st.taken_on_time, total_closed=tot)
    adh_s, ot_s = (
        f"{adh:.4f}" if adh is not None else "",
        f"{on_time:.4f}" if on_time is not None else "",
    )
    raw = [
        pseudo_id,
        status,
        period_days,
        st.taken,
        st.skipped,
        st.missed,
        adh_s,
        ot_s,
        st.triage_ok,
        st.triage_watch,
        st.triage_contact_doctor,
        st.triage_urgent,
        st.consultations_total,
        st.consultations_remote_resolved,
        st.escalations_total,
    ]
    return [neutralize_csv_cell(str(v)) for v in raw]


async def _count_open(
    s: AsyncSession, doctor_id: ids.DoctorId, patient_id: ids.PatientId | None = None
) -> tuple[int, int]:
    ew = [m.Escalation.doctor_id == doctor_id, m.Escalation.status.in_(("open", "ack"))]
    cw = [m.Consultation.doctor_id == doctor_id, m.Consultation.status != "closed"]
    if patient_id is not None:
        ew.append(m.Escalation.patient_id == patient_id)
        cw.append(m.Consultation.patient_id == patient_id)
    open_esc = int(await s.scalar(select(func.count(m.Escalation.id)).where(*ew)) or 0)
    open_cons = int(await s.scalar(select(func.count(m.Consultation.id)).where(*cw)) or 0)
    return (open_esc, open_cons)


async def get_doctor_overview(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, doctor_id: ids.DoctorId, days: int = 30
) -> DoctorOverviewReport:
    """Агрегирует сводные показатели приверженности и нагрузки по пациентам врача."""
    since = clock.now() - timedelta(days=_validate_days(days))
    async with uow_factory() as uow:
        s = uow.session
        ro, co, es = m.ReminderOccurrence, m.Consultation, m.Escalation
        occ_q = (
            select(ro.status, ro.due_at, ro.window_end, ro.first_sent_at, ro.closed_at)
            .join(m.Patient, ro.patient_id == m.Patient.id)
            .where(m.Patient.doctor_id == doctor_id, ro.due_at >= since)
        )
        taken = skipped = missed = taken_on_time = 0
        delivery_samples: list[calc.DeliveryLatencySample] = []
        daily: dict[str, list[int]] = {}
        for status, due_at, window_end, sent_at, closed_at in (await s.execute(occ_q)).all():
            if sent_at is not None and sent_at >= due_at:
                delivery_samples.append(calc.DeliveryLatencySample(due_at, sent_at))
            if status not in ("taken", "skipped", "missed"):
                continue
            b = daily.setdefault(due_at.astimezone(UTC).date().isoformat(), [0, 0, 0])
            if status == "taken":
                taken, b[0] = taken + 1, b[0] + 1
                taken_on_time += int(closed_at is not None and closed_at <= window_end)
            elif status == "skipped":
                skipped, b[1] = skipped + 1, b[1] + 1
            else:
                missed, b[2] = missed + 1, b[2] + 1
        daily_series = tuple(
            DailyAdherencePoint(
                d, t_, s_, m_, calc.compute_adherence_rate(taken=t_, skipped=s_, missed=m_)
            )
            for d, (t_, s_, m_) in sorted(daily.items())
        )
        cons_q = select(
            co.status, co.outcome, co.created_at, co.first_response_at, co.sla_deadline_at
        ).where(co.doctor_id == doctor_id, co.created_at >= since)
        c_remote = c_closed = 0
        resp_samples: list[calc.ResponseTimeSample] = []
        for status, outcome, created_at, first_resp, sla_deadline in (
            await s.execute(cons_q)
        ).all():
            if status == "closed" and outcome is not None:
                c_closed += 1
                c_remote += int(outcome == "remote_resolved")
            if sla_deadline is not None and first_resp is not None and first_resp >= created_at:
                resp_samples.append(calc.ResponseTimeSample(created_at, first_resp))
        open_esc, open_cons = await _count_open(s, doctor_id)
        esc_q = (
            select(es.reason, func.count(es.id))
            .where(es.doctor_id == doctor_id, es.created_at >= since)
            .group_by(es.reason)
        )
        esc_by_reason = {rsn: int(cnt) for rsn, cnt in (await s.execute(esc_q)).all()}

    overview = calc.calculate_overview_metrics(
        taken=taken,
        skipped=skipped,
        missed=missed,
        taken_on_time=taken_on_time,
        delivery_samples=delivery_samples,
        triage_ok=0,
        triage_watch=0,
        consultations_remote_resolved=c_remote,
        total_resolved_inquiries=c_closed,
        response_samples=resp_samples,
    )
    return DoctorOverviewReport(overview, open_esc, open_cons, esc_by_reason, daily_series)


async def get_patient_summary(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    patient_id: ids.PatientId,
    days: int = 30,
) -> PatientSummaryReport:
    """Возвращает сводку по одному пациенту при проверке принадлежности врачу."""
    period_days = _validate_days(days)
    since = clock.now() - timedelta(days=period_days)
    async with uow_factory() as uow:
        s = uow.session
        ro, ts, me, cr = m.ReminderOccurrence, m.TriageSession, m.MetricEntry, m.CheckinResponse
        pat = await s.scalar(
            select(m.Patient).where(m.Patient.id == patient_id, m.Patient.doctor_id == doctor_id)
        )
        if pat is None:
            logger.warning("patient_summary_not_found", doctor_id=str(doctor_id))
            raise NotFoundError("Patient not found.")
        occ_q = (
            select(ro.status, func.count(ro.id))
            .where(ro.patient_id == pat.id, ro.due_at >= since)
            .group_by(ro.status)
        )
        oc = {st: int(cnt) for st, cnt in (await s.execute(occ_q)).all()}
        taken, skipped, missed = oc.get("taken", 0), oc.get("skipped", 0), oc.get("missed", 0)
        open_esc, open_cons = await _count_open(s, doctor_id, patient_id)
        t_rows = (
            await s.scalars(
                select(ts).where(ts.patient_id == pat.id).order_by(ts.created_at.desc()).limit(10)
            )
        ).all()
        m_rows = (
            await s.scalars(
                select(me).where(me.patient_id == pat.id).order_by(me.measured_at.desc()).limit(20)
            )
        ).all()
        c_rows = (
            await s.scalars(
                select(cr).where(cr.patient_id == pat.id).order_by(cr.submitted_at.desc()).limit(10)
            )
        ).all()
        recent_triage = tuple(
            TriageBrief(ids.TriageSessionId(r.id), r.trigger, r.level, r.reason, r.created_at)
            for r in t_rows
        )
        recent_metrics = tuple(
            MetricBrief(ids.MetricEntryId(r.id), r.metric_key, r.value, r.measured_at, r.source)
            for r in m_rows
        )
        recent_checkins = tuple(
            CheckinBrief(
                ids.CheckinResponseId(r.id),
                ids.CheckinDefId(r.checkin_def_id),
                r.submitted_at,
                len(r.answers),
            )
            for r in c_rows
        )
        pseudo_id, status = ids.PatientPseudoId(pat.pseudo_id), pat.status

    return PatientSummaryReport(
        patient_id,
        pseudo_id,
        status,
        period_days,
        taken,
        skipped,
        missed,
        calc.compute_adherence_rate(taken=taken, skipped=skipped, missed=missed),
        open_esc,
        open_cons,
        recent_triage,
        recent_metrics,
        recent_checkins,
    )


async def export_anonymized_csv(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId | None = None,
    days: int = 30,
    actor_kind: Literal["doctor", "admin_cli"] | None = None,
) -> str:
    """Экспортирует обезличенную статистику пациентов в CSV без ПДн и инъекций."""
    period_days = _validate_days(days)
    resolved_actor_kind: Literal["doctor", "admin_cli"] = (
        actor_kind
        if actor_kind is not None
        else ("doctor" if doctor_id is not None else "admin_cli")
    )
    now = clock.now()
    since = now - timedelta(days=period_days)
    async with uow_factory() as uow:
        s = uow.session
        if resolved_actor_kind == "admin_cli" and doctor_id is not None:
            doc_exists = await s.scalar(select(m.Doctor.id).where(m.Doctor.id == doctor_id))
            if doc_exists is None:
                raise NotFoundError("Doctor not found.")
        ro, ts, co, es = m.ReminderOccurrence, m.TriageSession, m.Consultation, m.Escalation
        pat_q = select(m.Patient.id, m.Patient.pseudo_id, m.Patient.status).order_by(
            m.Patient.pseudo_id.asc()
        )
        if doctor_id is not None:
            pat_q = pat_q.where(m.Patient.doctor_id == doctor_id)
        patients = (await s.execute(pat_q)).all()
        stats: dict[UUID, _CsvStats] = {pid: _CsvStats() for pid, _, _ in patients}
        if stats:
            occ_q = (
                select(ro.patient_id, ro.status, ro.window_end, ro.closed_at)
                .join(m.Patient, ro.patient_id == m.Patient.id)
                .where(ro.due_at >= since)
            )
            if doctor_id is not None:
                occ_q = occ_q.where(m.Patient.doctor_id == doctor_id)
            for pid, status, w_end, closed_at in (await s.execute(occ_q)).all():
                st = stats.get(pid)
                if st is None:
                    continue
                if status == "taken":
                    st.taken += 1
                    st.taken_on_time += int(closed_at is not None and closed_at <= w_end)
                elif status == "skipped":
                    st.skipped += 1
                elif status == "missed":
                    st.missed += 1

            tri_q = (
                select(ts.patient_id, ts.level, func.count(ts.id))
                .join(m.Patient, ts.patient_id == m.Patient.id)
                .where(ts.created_at >= since)
                .group_by(ts.patient_id, ts.level)
            )
            if doctor_id is not None:
                tri_q = tri_q.where(m.Patient.doctor_id == doctor_id)
            for pid, lvl, cnt in (await s.execute(tri_q)).all():
                st = stats.get(pid)
                if st is not None and hasattr(st, f"triage_{lvl}"):
                    setattr(st, f"triage_{lvl}", int(getattr(st, f"triage_{lvl}")) + int(cnt))
            cons_q = select(co.patient_id, co.status, co.outcome).where(co.created_at >= since)
            if doctor_id is not None:
                cons_q = cons_q.where(co.doctor_id == doctor_id)
            for pid, status, outcome in (await s.execute(cons_q)).all():
                if pid in stats:
                    stats[pid].consultations_total += 1
                    stats[pid].consultations_remote_resolved += int(
                        status == "closed" and outcome == "remote_resolved"
                    )
            esc_q = (
                select(es.patient_id, func.count(es.id))
                .where(es.created_at >= since)
                .group_by(es.patient_id)
            )
            if doctor_id is not None:
                esc_q = esc_q.where(es.doctor_id == doctor_id)
            for pid, cnt in (await s.execute(esc_q)).all():
                if pid in stats:
                    stats[pid].escalations_total += int(cnt)
        append_doctor_audit(
            s,
            now=now,
            doctor_id=doctor_id,
            actor_kind=resolved_actor_kind,
            action="export_csv",
            entity="metrics",
            entity_id=None,
        )
        await uow.commit()

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([neutralize_csv_cell(col) for col in CSV_HEADERS])
    for pid, pseudo_id, status in patients:
        writer.writerow(_csv_row(pseudo_id, status, period_days, stats[pid]))
    return buf.getvalue()


__all__ = [
    "CSV_FORMULA_PREFIXES",
    "CSV_HEADERS",
    "CheckinBrief",
    "DailyAdherencePoint",
    "DoctorOverviewReport",
    "MetricBrief",
    "PatientSummaryReport",
    "TriageBrief",
    "export_anonymized_csv",
    "get_doctor_overview",
    "get_patient_summary",
    "neutralize_csv_cell",
]
