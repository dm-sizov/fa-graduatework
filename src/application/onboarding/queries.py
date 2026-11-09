from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from application import pagination as pg
from application.audit import append_doctor_audit, safe_dispatch
from application.escalations.queries import EscalationRecord
from application.onboarding import patient_history as ph
from application.onboarding._helpers import validate_quiet_hours
from application.onboarding.service import (
    UpdatePatientCommand,
    create_patient_and_invite_in_tx,
    update_patient_profile,
)
from application.plans.service import (
    CreatePlanVersionCommand,
    CreatePlanVersionResult,
    create_plan_version_in_tx,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain import errors, ids
from domain.metrics.calculator import compute_adherence_rate
from domain.protocol import ProtocolSpec
from infrastructure.clock import Clock
from infrastructure.db import models as m

_VALID_PATIENT_STATUSES = frozenset({"invited", "active", "paused", "unreachable", "withdrawn"})


@dataclass(frozen=True, slots=True)
class PlanSummaryRecord:
    id: ids.PlanId
    status: str
    template_id: ids.ProtocolTemplateId | None
    current_version_id: ids.PlanVersionId | None
    current_version_number: int | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class PatientSummaryRecord:
    id: ids.PatientId
    pseudo_id: ids.PatientPseudoId
    display_name: str
    timezone: str
    status: str
    quiet_hours: dict[str, str] | None
    show_medication_names: bool
    adherence_7d: float | None
    open_escalations: int
    open_consultations: int
    created_at: datetime
    telegram_connected: bool = False


@dataclass(frozen=True, slots=True)
class PatientPageResult:
    items: tuple[PatientSummaryRecord, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class AdherenceSummaryRecord:
    period_days: int
    taken: int
    skipped: int
    missed: int
    adherence_rate: float | None


@dataclass(frozen=True, slots=True)
class PatientDetailRecord:
    patient: PatientSummaryRecord
    active_plan: PlanSummaryRecord | None
    adherence_summary: AdherenceSummaryRecord
    recent_checkins: tuple[ph.CheckinBriefRecord, ...]
    recent_metrics: tuple[ph.MetricEntryRecord, ...]
    recent_triage: tuple[ph.TriageSessionRecord, ...]
    open_escalations: tuple[EscalationRecord, ...]
    dose_log: tuple[ph.DoseLogEntryRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class CreatePatientWithPlanResult:
    patient: PatientSummaryRecord
    invite_url: str | None
    plan: PlanSummaryRecord | None


def _normalize_quiet_hours(raw: dict[str, object] | None) -> dict[str, str] | None:
    if raw is None:
        return None
    s, e = raw.get("start"), raw.get("end")
    return {"start": s, "end": e} if isinstance(s, str) and isinstance(e, str) else None


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _rate(c: dict[str, int]) -> float | None:
    t, s, ms = c.get("taken", 0), c.get("skipped", 0), c.get("missed", 0)
    return compute_adherence_rate(taken=t, skipped=s, missed=ms)


def _to_patient_summary(
    pat: m.Patient, adh_7d: float | None, open_esc: int, open_cons: int
) -> PatientSummaryRecord:
    return PatientSummaryRecord(
        ids.PatientId(pat.id),
        ids.PatientPseudoId(pat.pseudo_id),
        pat.display_name,
        pat.timezone,
        pat.status,
        _normalize_quiet_hours(pat.quiet_hours),
        pat.show_medication_names,
        adh_7d,
        open_esc,
        open_cons,
        pat.created_at,
        pat.telegram_user_id is not None,
    )


async def _load_active_plan_summary(s: AsyncSession, patient_id: UUID) -> PlanSummaryRecord | None:
    pl = m.Plan
    pq = select(pl).where(pl.patient_id == patient_id, pl.status.in_(("active", "paused")))
    plan = await s.scalar(pq.order_by(pl.created_at.desc()).limit(1))
    if plan is None:
        cq = select(pl).where(pl.patient_id == patient_id, pl.status == "completed")
        plan = await s.scalar(cq.order_by(pl.updated_at.desc(), pl.created_at.desc()).limit(1))
    if plan is None:
        return None
    cv_id = plan.current_version_id
    ver_num: int | None = None
    if cv_id is not None:
        ver_num = await s.scalar(select(m.PlanVersion.number).where(m.PlanVersion.id == cv_id))
    tpl = ids.ProtocolTemplateId(plan.template_id) if plan.template_id is not None else None
    cv = ids.PlanVersionId(cv_id) if cv_id is not None else None
    return PlanSummaryRecord(
        ids.PlanId(plan.id), plan.status, tpl, cv, ver_num, plan.created_at, plan.updated_at
    )


async def list_patients(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    status: str | None = None,
    search: str | None = None,
    cursor: str | None = None,
    limit: int = pg.DEFAULT_PAGE_LIMIT,
) -> PatientPageResult:
    """Возвращает страницу пациентов врача и пакетно подгружает метрики без N+1."""
    page_limit = pg.validate_page_limit(limit)
    if status is not None and status not in _VALID_PATIENT_STATUSES:
        raise errors.ValidationError(f"Unsupported patient status: {status!r}.")
    cur = pg.decode_keyset_cursor(cursor) if cursor is not None else None
    since_7d = clock.now() - timedelta(days=7)
    p, ro, esc, cons = m.Patient, m.ReminderOccurrence, m.Escalation, m.Consultation
    stmt = select(p).where(p.doctor_id == doctor_id)
    if status is not None:
        stmt = stmt.where(p.status == status)
    if search and (clean := search.strip()):
        stmt = stmt.where(p.display_name.ilike(f"%{_escape_like(clean)}%", escape="\\"))
    if cur is not None:
        stmt = stmt.where(
            or_(p.created_at < cur.created_at, and_(p.created_at == cur.created_at, p.id < cur.id))
        )
    stmt = stmt.order_by(p.created_at.desc(), p.id.desc()).limit(page_limit + 1)
    async with uow_factory() as uow:
        s = uow.session
        rows = (await s.scalars(stmt)).all()
        has_more, page = len(rows) > page_limit, rows[:page_limit]
        if not page:
            return PatientPageResult((), None)
        pids = [row.id for row in page]
        occ_c: dict[UUID, dict[str, int]] = defaultdict(dict)
        occ_q = select(ro.patient_id, ro.status, func.count(ro.id)).where(
            ro.patient_id.in_(pids), ro.due_at >= since_7d
        )
        for pid, st, cnt in (await s.execute(occ_q.group_by(ro.patient_id, ro.status))).all():
            occ_c[pid][st] = int(cnt)
        esc_q = select(esc.patient_id, func.count(esc.id)).where(
            esc.doctor_id == doctor_id, esc.patient_id.in_(pids), esc.status.in_(("open", "ack"))
        )
        esc_c = {pid: int(cnt) for pid, cnt in (await s.execute(esc_q.group_by(esc.patient_id)))}
        cons_q = select(cons.patient_id, func.count(cons.id)).where(
            cons.doctor_id == doctor_id, cons.patient_id.in_(pids), cons.status != "closed"
        )
        cons_c = {pid: int(cnt) for pid, cnt in (await s.execute(cons_q.group_by(cons.patient_id)))}
        items = tuple(
            _to_patient_summary(r, _rate(occ_c[r.id]), esc_c.get(r.id, 0), cons_c.get(r.id, 0))
            for r in page
        )
        nxt = pg.encode_keyset_cursor(items[-1].created_at, items[-1].id) if has_more else None
        return PatientPageResult(items, nxt)


async def create_patient_with_optional_plan(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    display_name: str,
    timezone: str = "Europe/Moscow",
    template_id: ids.ProtocolTemplateId | None = None,
    quiet_hours: dict[str, str] | None = None,
    invite_ttl_hours: int = 72,
    bot_username: str = "",
    dispatcher: TaskDispatcher | None = None,
) -> CreatePatientWithPlanResult:
    clean_name = display_name.strip()
    if not clean_name or len(clean_name) > 120:
        raise errors.ValidationError(
            "display_name must be a non-blank string up to 120 characters."
        )
    if isinstance(invite_ttl_hours, bool) or invite_ttl_hours < 1:
        raise errors.ValidationError("invite_ttl_hours must be >= 1.")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise errors.ValidationError(f"Invalid IANA timezone: {timezone!r}.") from exc
    validated_qh = validate_quiet_hours(quiet_hours)

    now = clock.now()
    plan_res: CreatePlanVersionResult | None = None
    plan_rec: PlanSummaryRecord | None = None

    async with uow_factory() as uow:
        tpl_row: m.ProtocolTemplate | None = None
        spec: ProtocolSpec | None = None
        if template_id is not None:
            tpl_row = await uow.session.scalar(
                select(m.ProtocolTemplate).where(
                    m.ProtocolTemplate.id == template_id,
                    or_(
                        m.ProtocolTemplate.is_system.is_(True),
                        m.ProtocolTemplate.doctor_id == doctor_id,
                    ),
                )
            )
            if tpl_row is None:
                raise errors.NotFoundError("Protocol template not found.")
            try:
                spec = ProtocolSpec.model_validate(tpl_row.body)
            except PydanticValidationError as exc:
                raise errors.ProtocolValidationError(
                    "Stored protocol template body is invalid."
                ) from exc

        pat, created = await create_patient_and_invite_in_tx(
            uow.session,
            now=now,
            doctor_id=doctor_id,
            clean_name=clean_name,
            timezone=timezone,
            validated_qh=validated_qh,
            invite_ttl_hours=invite_ttl_hours,
            bot_username=bot_username,
        )
        if tpl_row is not None and spec is not None:
            note = f"Создан из шаблона «{tpl_row.title}» (v{tpl_row.version})"
            cmd = CreatePlanVersionCommand(doctor_id, created.patient_id, spec, template_id, note)
            plan_res = await create_plan_version_in_tx(uow.session, now=now, command=cmd)
            plan_rec = await _load_active_plan_summary(uow.session, pat.id)

        pat_rec = _to_patient_summary(pat, None, 0, 0)
        await uow.commit()

    if dispatcher is not None and plan_res is not None:
        await safe_dispatch(
            dispatcher.enqueue_materialize_reminders(),
            task_name="materialize_reminders",
        )
        for oid in plan_res.outbox_ids:
            await safe_dispatch(
                dispatcher.enqueue_deliver_outbox(oid),
                task_name="deliver_outbox",
            )
    return CreatePatientWithPlanResult(pat_rec, created.invite_link or created.raw_token, plan_rec)


async def get_patient_detail(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    patient_id: ids.PatientId,
    period_days: int = 30,
) -> PatientDetailRecord:
    """Возвращает карточку пациента, историю событий и фиксирует просмотр в аудите."""
    if isinstance(period_days, bool) or period_days < 1 or period_days > 365:
        raise errors.ValidationError("period_days must be an integer between 1 and 365.")
    now = clock.now()
    since_7d, since_p = now - timedelta(days=7), now - timedelta(days=period_days)
    ro, p = m.ReminderOccurrence, m.Patient
    async with uow_factory() as uow:
        s = uow.session
        pat = await s.scalar(select(p).where(p.id == patient_id, p.doctor_id == doctor_id))
        if pat is None:
            raise errors.NotFoundError("Patient not found.")
        active_plan = await _load_active_plan_summary(s, pat.id)
        occ_q = select(ro.status, ro.due_at).where(
            ro.patient_id == pat.id, ro.due_at >= min(since_7d, since_p)
        )
        c7, cp = defaultdict[str, int](int), defaultdict[str, int](int)
        for st, due_at in (await s.execute(occ_q)).all():
            if due_at >= since_7d:
                c7[st] += 1
            if due_at >= since_p:
                cp[st] += 1
        adh = AdherenceSummaryRecord(
            period_days, cp["taken"], cp["skipped"], cp["missed"], _rate(cp)
        )
        open_esc, open_cons, chks, mets, tris, escs = await ph.load_patient_activity_and_counts(
            s, doctor_id=doctor_id, patient_id=pat.id, display_name=pat.display_name
        )
        dose_log = await ph.load_patient_dose_log(
            s, patient_id=pat.id, pseudo_id=pat.pseudo_id, now=now
        )
        pat_sum = _to_patient_summary(pat, _rate(c7), open_esc, open_cons)
        append_doctor_audit(
            s,
            now=now,
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="view_patient",
            entity="patient",
            entity_id=pat.id,
        )
        await uow.commit()
        return PatientDetailRecord(pat_sum, active_plan, adh, chks, mets, tris, escs, dose_log)


async def update_and_load_patient(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    command: UpdatePatientCommand,
    *,
    dispatcher: TaskDispatcher | None = None,
) -> PatientSummaryRecord:
    await update_patient_profile(uow_factory, clock, command, dispatcher=dispatcher)
    since_7d = clock.now() - timedelta(days=7)
    p, ro, esc, cons = m.Patient, m.ReminderOccurrence, m.Escalation, m.Consultation
    async with uow_factory() as uow:
        s = uow.session
        pat = await s.scalar(
            select(p).where(p.id == command.patient_id, p.doctor_id == command.doctor_id)
        )
        if pat is None:
            raise errors.NotFoundError("Patient not found.")
        occ_q = select(ro.status, func.count(ro.id)).where(
            ro.patient_id == pat.id, ro.due_at >= since_7d
        )
        c7 = {st: int(cnt) for st, cnt in (await s.execute(occ_q.group_by(ro.status))).all()}
        open_esc = int(
            await s.scalar(
                select(func.count(esc.id)).where(
                    esc.doctor_id == command.doctor_id,
                    esc.patient_id == pat.id,
                    esc.status.in_(("open", "ack")),
                )
            )
            or 0
        )
        open_cons = int(
            await s.scalar(
                select(func.count(cons.id)).where(
                    cons.doctor_id == command.doctor_id,
                    cons.patient_id == pat.id,
                    cons.status != "closed",
                )
            )
            or 0
        )
        return _to_patient_summary(pat, _rate(c7), open_esc, open_cons)


__all__ = [
    "AdherenceSummaryRecord",
    "CreatePatientWithPlanResult",
    "PatientDetailRecord",
    "PatientPageResult",
    "PatientSummaryRecord",
    "PlanSummaryRecord",
    "create_patient_with_optional_plan",
    "get_patient_detail",
    "list_patients",
    "update_and_load_patient",
]
