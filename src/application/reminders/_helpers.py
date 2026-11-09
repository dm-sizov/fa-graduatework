from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import append_event_log, insert_outbox_in_tx, safe_dispatch
from application.escalations.service import create_escalation_in_tx
from application.ports import InlineButton, OutboundMessage, TaskDispatcher
from domain.escalation import ClosedOccurrenceRecord, evaluate_adherence_escalation
from domain.ids import (
    EscalationId,
    OccurrenceId,
    OutboxId,
    PatientId,
    PatientPseudoId,
    PlanItemId,
    PlanVersionId,
)
from domain.protocol.schema import EscalationPolicySpec, ScheduleSpec
from domain.schedule import QuietHours, materialize_occurrences
from i18n import pluralize_ru, t
from infrastructure.db.models import (
    AdherenceEvent,
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ReminderOccurrence,
)

TERMINAL_STATUSES: frozenset[str] = frozenset({"taken", "skipped", "missed", "cancelled"})

DispatchOutcome = Literal[
    "dispatched",
    "window_closed",
    "not_due_yet",
    "max_attempts_reached",
    "skipped_inactive_or_terminal",
    "not_found",
]


@dataclass(frozen=True, slots=True)
class MaterializeResult:
    plans_processed: int
    created_occurrences: int
    occurrence_ids: tuple[OccurrenceId, ...]


@dataclass(frozen=True, slots=True)
class DispatchReminderResult:
    occurrence_id: OccurrenceId
    outcome: DispatchOutcome
    attempt: int
    outbox_ids: tuple[OutboxId, ...] = ()
    next_send_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class RecordActionResult:
    occurrence_id: OccurrenceId
    changed: bool
    status: str
    message_key: str
    next_send_at: datetime | None = None
    snooze_minutes: int | None = None
    escalation_ids: tuple[EscalationId, ...] = ()
    outbox_ids: tuple[OutboxId, ...] = ()


@dataclass(frozen=True, slots=True)
class CloseWindowResult:
    occurrence_id: OccurrenceId
    closed: bool
    status: str | None
    escalation_ids: tuple[EscalationId, ...] = ()
    outbox_ids: tuple[OutboxId, ...] = ()


def get_int(raw: Mapping[str, object], key: str, default: int) -> int:
    val = raw.get(key)
    return val if isinstance(val, int) and not isinstance(val, bool) else default


def get_float(raw: Mapping[str, object], key: str, default: float) -> float:
    val = raw.get(key)
    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else default


def parse_quiet_hours(raw: Mapping[str, object] | None) -> QuietHours | None:
    if raw is None:
        return None
    start_raw, end_raw = raw.get("start"), raw.get("end")
    if not isinstance(start_raw, str) or not isinstance(end_raw, str):
        return None
    try:
        sh, sm = (int(p) for p in start_raw.split(":"))
        eh, em = (int(p) for p in end_raw.split(":"))
        return QuietHours(start=time(hour=sh, minute=sm), end=time(hour=eh, minute=em))
    except (ValueError, TypeError):
        return None


async def lock_occurrence(
    session: AsyncSession,
    occurrence_id: OccurrenceId,
) -> ReminderOccurrence | None:
    return await session.scalar(
        select(ReminderOccurrence).where(ReminderOccurrence.id == occurrence_id).with_for_update()
    )


async def dispatch_outboxes(
    dispatcher: TaskDispatcher | None,
    outbox_ids: list[OutboxId],
) -> None:
    if dispatcher is None:
        return
    for oid in outbox_ids:
        await safe_dispatch(dispatcher.enqueue_deliver_outbox(oid), task_name="deliver_outbox")


async def evaluate_adherence_in_tx(
    session: AsyncSession,
    *,
    patient: Patient,
    plan_item: PlanItem,
    occurrence_id: OccurrenceId,
    now: datetime,
    base_url: str,
) -> tuple[list[EscalationId], OutboxId | None, list[OutboxId]]:
    # Сбрасываем обновления текущей транзакции (autoflush=False), чтобы выборка учла закрытый слот
    await session.flush()
    policy = EscalationPolicySpec(
        consecutive_misses=get_int(plan_item.escalation_policy, "consecutive_misses", 3),
        rate_threshold=get_float(plan_item.escalation_policy, "rate_threshold", 0.7),
        rate_window_days=get_int(plan_item.escalation_policy, "rate_window_days", 7),
    )
    lookback = now - timedelta(days=max(30, policy.rate_window_days))
    rows = (
        await session.scalars(
            select(ReminderOccurrence).where(
                ReminderOccurrence.patient_id == patient.id,
                ReminderOccurrence.status.in_(("taken", "skipped", "missed")),
                ReminderOccurrence.closed_at.is_not(None),
                ReminderOccurrence.due_at >= lookback,
            )
        )
    ).all()

    records: list[ClosedOccurrenceRecord] = [
        ClosedOccurrenceRecord(
            occurrence_id=OccurrenceId(r.id),
            plan_item_id=PlanItemId(r.plan_item_id),
            due_at=r.due_at,
            closed_at=r.closed_at,
            status=(
                "taken"
                if r.status == "taken"
                else ("skipped" if r.status == "skipped" else "missed")
            ),
        )
        for r in rows
        if r.closed_at is not None
    ]

    res = evaluate_adherence_escalation(
        patient_id=PatientId(patient.id), occurrences=records, policy=policy, now=now
    )
    nudge_oid: OutboxId | None = None
    if (
        res.send_soft_nudge
        and res.soft_nudge_missed_count is not None
        and patient.telegram_user_id is not None
    ):
        nudge_msg = OutboundMessage(
            text=t(
                "adherence_soft_nudge",
                missed_count=res.soft_nudge_missed_count,
                missed_phrase=pluralize_ru(
                    res.soft_nudge_missed_count,
                    "пропущенную отметку",
                    "пропущенные отметки",
                    "пропущенных отметок",
                ),
            )
        )
        nudge_oid = await insert_outbox_in_tx(
            session,
            recipient_type="patient",
            recipient_id=patient.id,
            message=nudge_msg,
            dedup_key=f"nudge:{patient.id.hex}:{occurrence_id.hex}",
            now=now,
        )

    esc_ids: list[EscalationId] = []
    doc_oids: list[OutboxId] = []
    for decision in res.escalations:
        esc_res = await create_escalation_in_tx(
            session,
            patient=patient,
            reason=decision.reason,
            level=decision.level,
            context=decision.context,
            dedup_key=decision.dedup_key,
            now=now,
            base_url=base_url,
        )
        if esc_res.created:
            esc_ids.append(esc_res.escalation_id)
        if esc_res.outbox_id is not None:
            doc_oids.append(esc_res.outbox_id)
    return (esc_ids, nudge_oid, doc_oids)


async def insert_adherence_event(
    session: AsyncSession,
    *,
    occ: ReminderOccurrence,
    action: Literal["taken", "skipped", "snoozed", "missed"],
    idempotency_key: str,
    source: Literal["telegram_callback", "system_window", "simulator"],
    now: datetime,
) -> bool:
    ev_id = await session.scalar(
        postgresql.insert(AdherenceEvent)
        .values(
            id=uuid4(),
            occurrence_id=occ.id,
            patient_id=occ.patient_id,
            action=action,
            idempotency_key=idempotency_key,
            source=source,
            at=now,
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(AdherenceEvent.id)
    )
    return ev_id is not None


async def close_window_in_tx(
    session: AsyncSession,
    *,
    occ: ReminderOccurrence,
    patient: Patient,
    plan_item: PlanItem,
    now: datetime,
    base_url: str,
) -> tuple[bool, list[EscalationId], list[OutboxId]]:
    if occ.status in TERMINAL_STATUSES or now < occ.window_end:
        return (False, [], [])

    version = await session.get(PlanVersion, plan_item.plan_version_id)
    plan = await session.get(Plan, version.plan_id) if version is not None else None
    is_active_current = (
        patient.status == "active"
        and patient.deleted_at is None
        and plan is not None
        and plan.status == "active"
        and plan.current_version_id == plan_item.plan_version_id
    )
    if not is_active_current:
        occ.status = "cancelled"
        occ.closed_at = now
        append_event_log(
            session,
            now=now,
            actor_type="system",
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="reminder_window_cancelled",
            payload={"occurrence_id": str(occ.id)},
        )
        return (True, [], [])

    inserted = await insert_adherence_event(
        session,
        occ=occ,
        action="missed",
        idempotency_key=f"occ:{occ.id.hex}:terminal",
        source="system_window",
        now=now,
    )
    if not inserted:
        return (False, [], [])

    occ.status = "missed"
    occ.closed_at = now
    append_event_log(
        session,
        now=now,
        actor_type="system",
        patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
        event_type="reminder_window_missed",
        payload={"occurrence_id": str(occ.id)},
    )
    esc_ids, nudge_oid, doc_oids = await evaluate_adherence_in_tx(
        session,
        patient=patient,
        plan_item=plan_item,
        occurrence_id=OccurrenceId(occ.id),
        now=now,
        base_url=base_url,
    )
    outbox_ids = ([nudge_oid] if nudge_oid is not None else []) + doc_oids
    return (True, esc_ids, outbox_ids)


def build_reminder_message(
    *,
    occurrence_id: OccurrenceId,
    due_at: datetime,
    attempt: int,
    patient: Patient,
    item: PlanItem,
) -> OutboundMessage:
    due_time = due_at.astimezone(ZoneInfo(patient.timezone)).strftime("%H:%M")
    if attempt == 1:
        text = (
            t(
                "reminder_named",
                due_time=due_time,
                title=item.title,
                instructions=item.instructions,
            )
            if patient.show_medication_names
            else t("reminder_neutral", due_time=due_time)
        )
    else:
        text = t("reminder_repeat", attempt=attempt, due_time=due_time)

    done_btn_key = "btn_taken" if item.kind == "medication" else "btn_done"
    return OutboundMessage(
        text=text,
        buttons=(
            (
                InlineButton(text=t(done_btn_key), callback_data=f"r:{occurrence_id.hex}:t"),
                InlineButton(text=t("btn_skipped"), callback_data=f"r:{occurrence_id.hex}:s"),
                InlineButton(text=t("btn_snooze"), callback_data=f"r:{occurrence_id.hex}:z"),
            ),
        ),
    )


async def materialize_item_in_tx(
    session: AsyncSession,
    *,
    patient: Patient,
    version: PlanVersion,
    item: PlanItem,
    now: datetime,
    horizon_days: int,
    quiet_hours: QuietHours | None,
) -> list[tuple[OccurrenceId, datetime, datetime]]:
    tz = ZoneInfo(patient.timezone)
    schedule = ScheduleSpec.model_validate(item.schedule)
    if schedule.start_on is None and (
        schedule.duration_days is not None or schedule.interval_hours is not None
    ):
        schedule = schedule.model_copy(
            update={"start_on": version.created_at.astimezone(tz).date()}
        )
    planned = materialize_occurrences(
        schedule=schedule,
        window_minutes=item.window_minutes,
        timezone_name=patient.timezone,
        now=now,
        horizon_days=horizon_days,
        item_key=item.id.hex,
        plan_item_id=PlanItemId(item.id),
        quiet_hours=quiet_hours,
        plan_version_id=PlanVersionId(version.id),
    )
    created: list[tuple[OccurrenceId, datetime, datetime]] = []
    for occ in planned:
        row = (
            await session.execute(
                postgresql.insert(ReminderOccurrence)
                .values(
                    id=uuid4(),
                    plan_item_id=item.id,
                    patient_id=patient.id,
                    due_at=occ.due_at,
                    next_send_at=occ.next_send_at,
                    window_end=occ.window_end,
                    status="scheduled",
                    attempt=0,
                    snooze_count=0,
                )
                .on_conflict_do_nothing(index_elements=["plan_item_id", "due_at"])
                .returning(
                    ReminderOccurrence.id,
                    ReminderOccurrence.next_send_at,
                    ReminderOccurrence.window_end,
                )
            )
        ).first()
        if row is not None:
            created.append((OccurrenceId(row[0]), row[1], row[2]))
    return created
