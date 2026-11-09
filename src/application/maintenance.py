from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import String, and_, cast, delete, exists, func, or_, select, update

from application.audit import safe_dispatch
from application.onboarding import erase_patient_data_delete
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.ids import ConsultationId, LlmArtifactId, OccurrenceId, OutboxId, PatientId
from infrastructure.clock import Clock
from infrastructure.db.models import (
    AdherenceEvent,
    CheckinResponse,
    Consultation,
    DialogState,
    DoctorSession,
    Escalation,
    InboundDedup,
    Invite,
    LlmArtifact,
    MetricEntry,
    Outbox,
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ReminderOccurrence,
    TriageSession,
)
from infrastructure.storage import AttachmentStorage

LLM_SWEEP_GRACE_SECONDS: int = 60
SWEEP_BATCH_LIMIT: int = 500


@dataclass(frozen=True, slots=True)
class SweepSummary:
    due_reminders: int
    expired_windows: int
    pending_outbox: int
    overdue_sla: int
    pending_llm_artifacts: int = 0


@dataclass(frozen=True, slots=True)
class CleanupSummary:
    deleted_dedup: int
    deleted_sessions: int
    erased_patients: int


async def sweep_pending_work_once(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
) -> SweepSummary:
    """Находит невыполненную работу в PostgreSQL и ставит ID-задачи в брокер."""
    now = clock.now()
    llm_cutoff = now - timedelta(seconds=LLM_SWEEP_GRACE_SECONDS)
    due_occ_ids: list[OccurrenceId] = []
    expired_occ_ids: list[OccurrenceId] = []
    pending_box_ids: list[OutboxId] = []
    overdue_cons_ids: list[ConsultationId] = []
    pending_llm_ids: list[LlmArtifactId] = []

    async with uow_factory() as uow:
        due_rows = (
            await uow.session.execute(
                select(
                    ReminderOccurrence.id,
                    ReminderOccurrence.status,
                    ReminderOccurrence.attempt,
                    PlanItem.remind_policy,
                )
                .join(PlanItem, ReminderOccurrence.plan_item_id == PlanItem.id)
                .join(Plan, Plan.current_version_id == PlanItem.plan_version_id)
                .join(Patient, ReminderOccurrence.patient_id == Patient.id)
                .where(
                    Patient.status == "active",
                    Patient.deleted_at.is_(None),
                    Plan.patient_id == ReminderOccurrence.patient_id,
                    Plan.status == "active",
                    ReminderOccurrence.status.in_(("scheduled", "snoozed", "sent")),
                    ReminderOccurrence.next_send_at <= now,
                    ReminderOccurrence.window_end > now,
                )
                .order_by(ReminderOccurrence.next_send_at.asc(), ReminderOccurrence.id.asc())
                .limit(SWEEP_BATCH_LIMIT)
            )
        ).all()
        for occ_id, status, attempt, policy in due_rows:
            if status == "sent":
                raw_rc = policy.get("repeat_count", 0)
                repeat_count = (
                    raw_rc if isinstance(raw_rc, int) and not isinstance(raw_rc, bool) else 0
                )
                if attempt >= 1 + repeat_count:
                    continue
            due_occ_ids.append(OccurrenceId(occ_id))

        # Истёкшие окна: активные отправляем в close_window, неактивные/устаревшие отменяем
        exp_rows = (
            await uow.session.execute(
                select(
                    ReminderOccurrence.id,
                    Patient.status,
                    Patient.deleted_at,
                    Plan.status,
                    Plan.current_version_id,
                    PlanItem.plan_version_id,
                )
                .join(Patient, ReminderOccurrence.patient_id == Patient.id)
                .join(PlanItem, ReminderOccurrence.plan_item_id == PlanItem.id)
                .join(PlanVersion, PlanItem.plan_version_id == PlanVersion.id)
                .join(Plan, PlanVersion.plan_id == Plan.id)
                .where(
                    ReminderOccurrence.status.in_(("scheduled", "sent", "snoozed")),
                    ReminderOccurrence.window_end <= now,
                )
                .order_by(ReminderOccurrence.window_end.asc(), ReminderOccurrence.id.asc())
                .limit(SWEEP_BATCH_LIMIT)
            )
        ).all()
        stale_expired_ids: list[UUID] = []
        for occ_id, p_status, p_deleted_at, plan_status, cur_ver_id, item_ver_id in exp_rows:
            if (
                p_status == "active"
                and p_deleted_at is None
                and plan_status == "active"
                and cur_ver_id == item_ver_id
            ):
                expired_occ_ids.append(OccurrenceId(occ_id))
            else:
                stale_expired_ids.append(occ_id)
        if stale_expired_ids:
            await uow.session.execute(
                update(ReminderOccurrence)
                .where(
                    ReminderOccurrence.id.in_(stale_expired_ids),
                    ReminderOccurrence.status.in_(("scheduled", "sent", "snoozed")),
                )
                .values(status="cancelled", closed_at=now)
            )
            await uow.commit()

        box_rows = (
            await uow.session.scalars(
                select(Outbox.id)
                .where(
                    Outbox.status.in_(("pending", "failed")),
                    Outbox.next_attempt_at <= now,
                    Outbox.attempts < Outbox.max_attempts,
                )
                .order_by(Outbox.next_attempt_at.asc(), Outbox.id.asc())
                .limit(SWEEP_BATCH_LIMIT)
            )
        ).all()
        pending_box_ids = [OutboxId(bid) for bid in box_rows]

        sla_key_expr = "sla:" + func.replace(cast(Consultation.id, String), "-", "")
        sla_exists = exists(select(Escalation.id).where(Escalation.dedup_key == sla_key_expr))
        cons_rows = (
            await uow.session.scalars(
                select(Consultation.id)
                .join(Patient, Consultation.patient_id == Patient.id)
                .where(
                    Patient.status != "withdrawn",
                    Patient.deleted_at.is_(None),
                    Consultation.status == "queued",
                    Consultation.first_response_at.is_(None),
                    Consultation.sla_deadline_at.is_not(None),
                    Consultation.sla_deadline_at <= now,
                    ~sla_exists,
                )
                .order_by(Consultation.sla_deadline_at.asc(), Consultation.id.asc())
                .limit(SWEEP_BATCH_LIMIT)
            )
        ).all()
        overdue_cons_ids = [ConsultationId(cid) for cid in cons_rows]

        # Зависшие pending LLM-артефакты старше порога (защита от потери задачи)
        llm_rows = (
            await uow.session.scalars(
                select(LlmArtifact.id)
                .where(
                    LlmArtifact.status == "pending",
                    LlmArtifact.created_at <= llm_cutoff,
                )
                .order_by(LlmArtifact.created_at.asc(), LlmArtifact.id.asc())
                .limit(SWEEP_BATCH_LIMIT)
            )
        ).all()
        pending_llm_ids = [LlmArtifactId(aid) for aid in llm_rows]

    for occ_id in due_occ_ids:
        await safe_dispatch(dispatcher.enqueue_send_reminder(occ_id), task_name="send_reminder")
    for occ_id in expired_occ_ids:
        await safe_dispatch(dispatcher.enqueue_close_window(occ_id), task_name="close_window")
    for box_id in pending_box_ids:
        await safe_dispatch(dispatcher.enqueue_deliver_outbox(box_id), task_name="deliver_outbox")
    for cons_id in overdue_cons_ids:
        await safe_dispatch(
            dispatcher.enqueue_check_consultation_sla(cons_id),
            task_name="check_consultation_sla",
        )
    for aid in pending_llm_ids:
        await safe_dispatch(
            dispatcher.enqueue_llm_artifact(aid),
            task_name="generate_llm_artifact",
        )

    return SweepSummary(
        due_reminders=len(due_occ_ids),
        expired_windows=len(expired_occ_ids),
        pending_outbox=len(pending_box_ids),
        overdue_sla=len(overdue_cons_ids),
        pending_llm_artifacts=len(pending_llm_ids),
    )


async def run_cleanup_and_retention(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    retention_days: int,
    storage: AttachmentStorage | None = None,
) -> CleanupSummary:
    """Удаляет устаревшие технические записи и обезличивает неактивных пациентов."""
    now = clock.now()
    tech_cutoff = now - timedelta(days=7)
    retention_cutoff = now - timedelta(days=retention_days)

    async with uow_factory() as uow:
        dedup_ids = (
            await uow.session.scalars(
                delete(InboundDedup)
                .where(InboundDedup.received_at < tech_cutoff)
                .returning(InboundDedup.update_id)
            )
        ).all()
        sess_ids = (
            await uow.session.scalars(
                delete(DoctorSession)
                .where(
                    or_(
                        DoctorSession.expires_at < tech_cutoff,
                        DoctorSession.revoked_at < tech_cutoff,
                    )
                )
                .returning(DoctorSession.id)
            )
        ).all()

        await uow.session.execute(delete(DialogState).where(DialogState.expires_at < now))

        recent_adherence = exists(
            select(AdherenceEvent.id).where(
                AdherenceEvent.patient_id == Patient.id,
                AdherenceEvent.at >= retention_cutoff,
            )
        )
        recent_triage = exists(
            select(TriageSession.id).where(
                TriageSession.patient_id == Patient.id,
                TriageSession.created_at >= retention_cutoff,
            )
        )
        recent_cons = exists(
            select(Consultation.id).where(
                Consultation.patient_id == Patient.id,
                Consultation.created_at >= retention_cutoff,
            )
        )
        recent_checkin = exists(
            select(CheckinResponse.id).where(
                CheckinResponse.patient_id == Patient.id,
                CheckinResponse.submitted_at >= retention_cutoff,
            )
        )
        recent_metric = exists(
            select(MetricEntry.id).where(
                MetricEntry.patient_id == Patient.id,
                MetricEntry.measured_at >= retention_cutoff,
            )
        )
        has_open_plan = exists(
            select(Plan.id).where(
                Plan.patient_id == Patient.id,
                Plan.status.in_(("active", "paused")),
            )
        )
        active_invite = exists(
            select(Invite.id).where(
                Invite.patient_id == Patient.id,
                Invite.used_at.is_(None),
                Invite.expires_at > now,
            )
        )
        stale_patient_ids = (
            await uow.session.scalars(
                select(Patient.id).where(
                    Patient.deleted_at.is_(None),
                    Patient.created_at < retention_cutoff,
                    or_(
                        and_(
                            Patient.status.in_(("withdrawn", "paused", "unreachable")),
                            ~recent_adherence,
                            ~recent_triage,
                            ~recent_cons,
                            ~recent_checkin,
                            ~recent_metric,
                        ),
                        and_(
                            Patient.status == "active",
                            ~has_open_plan,
                            ~recent_adherence,
                            ~recent_triage,
                            ~recent_cons,
                            ~recent_checkin,
                            ~recent_metric,
                        ),
                        and_(
                            Patient.status == "invited",
                            ~active_invite,
                        ),
                    ),
                )
            )
        ).all()
        await uow.commit()

    erased = 0
    for pid in stale_patient_ids:
        await erase_patient_data_delete(
            uow_factory,
            clock,
            patient_id=PatientId(pid),
            storage=storage,
            actor_type="system",
        )
        erased += 1

    return CleanupSummary(
        deleted_dedup=len(dedup_ids),
        deleted_sessions=len(sess_ids),
        erased_patients=erased,
    )


__all__ = [
    "LLM_SWEEP_GRACE_SECONDS",
    "SWEEP_BATCH_LIMIT",
    "CleanupSummary",
    "SweepSummary",
    "run_cleanup_and_retention",
    "sweep_pending_work_once",
]
