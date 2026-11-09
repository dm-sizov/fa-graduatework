from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import select

from application.audit import append_event_log, insert_outbox_in_tx, safe_dispatch
from application.ports import TaskDispatcher
from application.reminders._helpers import (
    TERMINAL_STATUSES,
    CloseWindowResult,
    DispatchOutcome,
    DispatchReminderResult,
    MaterializeResult,
    RecordActionResult,
    build_reminder_message,
    close_window_in_tx,
    dispatch_outboxes,
    evaluate_adherence_in_tx,
    get_int,
    insert_adherence_event,
    lock_occurrence,
    materialize_item_in_tx,
    parse_quiet_hours,
)
from application.uow import UnitOfWorkFactory
from domain.errors import ConsentRequiredError, ForbiddenError, NotFoundError
from domain.ids import (
    EscalationId,
    OccurrenceId,
    OutboxId,
    PatientId,
    PatientPseudoId,
)
from infrastructure.clock import Clock
from infrastructure.db.models import (
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
)


async def materialize_all(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    horizon_days: int = 7,
    dispatcher: TaskDispatcher | None = None,
) -> MaterializeResult:
    """Материализует будущие напоминания для всех активных планов без дубликатов."""
    now = clock.now()
    created: list[tuple[OccurrenceId, datetime, datetime]] = []

    async with uow_factory() as uow:
        active_rows = (
            await uow.session.execute(
                select(Plan, Patient, PlanVersion)
                .join(Patient, Plan.patient_id == Patient.id)
                .join(PlanVersion, Plan.current_version_id == PlanVersion.id)
                .where(
                    Plan.status == "active",
                    Plan.current_version_id.is_not(None),
                    Patient.status == "active",
                    Patient.deleted_at.is_(None),
                )
            )
        ).all()

        version_ids = [ver.id for _, _, ver in active_rows]
        items_by_ver: dict[UUID, list[PlanItem]] = {}
        if version_ids:
            for item in (
                await uow.session.scalars(
                    select(PlanItem).where(PlanItem.plan_version_id.in_(version_ids))
                )
            ).all():
                items_by_ver.setdefault(item.plan_version_id, []).append(item)

        for _, patient, version in active_rows:
            quiet_hours = parse_quiet_hours(patient.quiet_hours)
            for item in items_by_ver.get(version.id, ()):
                created.extend(
                    await materialize_item_in_tx(
                        uow.session,
                        patient=patient,
                        version=version,
                        item=item,
                        now=now,
                        horizon_days=horizon_days,
                        quiet_hours=quiet_hours,
                    )
                )
        await uow.commit()

    if dispatcher is not None:
        for occ_id, next_send_at, window_end in created:
            await safe_dispatch(
                dispatcher.schedule_send_reminder(occ_id, next_send_at),
                task_name="send_reminder",
            )
            await safe_dispatch(
                dispatcher.schedule_close_window(occ_id, window_end),
                task_name="close_window",
            )
    return MaterializeResult(
        len(active_rows), len(created), tuple(occ_id for occ_id, _, _ in created)
    )


async def dispatch_due_reminder(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    occurrence_id: OccurrenceId,
    *,
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> DispatchReminderResult:
    """Ставит уведомление по напоминанию в outbox или закрывает истёкшее окно."""
    now = clock.now()
    outbox_ids: list[OutboxId] = []
    repeat_at: datetime | None = None

    async with uow_factory() as uow:
        occ = await lock_occurrence(uow.session, occurrence_id)
        if occ is None:
            return DispatchReminderResult(occurrence_id, "not_found", 0)

        patient = await uow.session.get(Patient, occ.patient_id)
        item = await uow.session.get(PlanItem, occ.plan_item_id)
        ver = await uow.session.get(PlanVersion, item.plan_version_id) if item else None
        plan = await uow.session.get(Plan, ver.plan_id) if ver else None
        if (
            patient is None
            or item is None
            or plan is None
            or patient.status != "active"
            or plan.status != "active"
            or plan.current_version_id != item.plan_version_id
            or occ.status in TERMINAL_STATUSES
        ):
            return DispatchReminderResult(
                occurrence_id, "skipped_inactive_or_terminal", occ.attempt
            )

        if now >= occ.window_end:
            _, _, closed_oids = await close_window_in_tx(
                uow.session,
                occ=occ,
                patient=patient,
                plan_item=item,
                now=now,
                base_url=base_url,
            )
            outbox_ids.extend(closed_oids)
            await uow.commit()
            outcome: DispatchOutcome = "window_closed"
            final_attempt, final_next = occ.attempt, None
        elif occ.next_send_at > now:
            return DispatchReminderResult(
                occurrence_id, "not_due_yet", occ.attempt, (), occ.next_send_at
            )
        else:
            repeat_count = get_int(item.remind_policy, "repeat_count", 0)
            repeat_every_min = get_int(item.remind_policy, "repeat_every_min", 15)
            new_attempt = occ.attempt + 1
            # Лимит repeat_count ограничивает автоповторы; snooze ограничен max_snoozes и окном
            if occ.status == "sent" and new_attempt > 1 + repeat_count:
                occ.next_send_at = occ.window_end
                await uow.commit()
                return DispatchReminderResult(
                    occurrence_id, "max_attempts_reached", occ.attempt, (), occ.next_send_at
                )

            msg = build_reminder_message(
                occurrence_id=occurrence_id,
                due_at=occ.due_at,
                attempt=new_attempt,
                patient=patient,
                item=item,
            )
            oid = await insert_outbox_in_tx(
                uow.session,
                recipient_type="patient",
                recipient_id=patient.id,
                message=msg,
                dedup_key=f"rem:{occurrence_id.hex}:att:{new_attempt}",
                now=now,
            )
            if oid is not None:
                outbox_ids.append(oid)

            occ.status, occ.attempt = "sent", new_attempt
            occ.first_sent_at = occ.first_sent_at or now
            next_repeat = now + timedelta(minutes=repeat_every_min)
            if new_attempt < 1 + repeat_count and next_repeat < occ.window_end:
                occ.next_send_at = repeat_at = next_repeat
            else:
                occ.next_send_at = occ.window_end

            append_event_log(
                uow.session,
                now=now,
                actor_type="system",
                patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
                event_type="reminder_dispatched",
                payload={"occurrence_id": str(occurrence_id), "attempt": new_attempt},
            )
            await uow.commit()
            outcome, final_attempt, final_next = "dispatched", new_attempt, occ.next_send_at

    await dispatch_outboxes(dispatcher, outbox_ids)
    if dispatcher is not None and repeat_at is not None:
        await safe_dispatch(
            dispatcher.schedule_send_reminder(occurrence_id, repeat_at),
            task_name="send_reminder",
        )
    return DispatchReminderResult(
        occurrence_id, outcome, final_attempt, tuple(outbox_ids), final_next
    )


async def record_patient_action(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    occurrence_id: OccurrenceId,
    action: Literal["taken", "skipped", "snoozed"],
    source: Literal["telegram_callback", "simulator"] = "telegram_callback",
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> RecordActionResult:
    """Фиксирует отметку пациента по напоминанию под блокировкой FOR UPDATE."""
    now = clock.now()
    outbox_ids: list[OutboxId] = []
    esc_ids: list[EscalationId] = []
    snooze_next: datetime | None = None
    snooze_min: int | None = None
    final_status = ""

    async with uow_factory() as uow:
        occ = await lock_occurrence(uow.session, occurrence_id)
        if occ is None:
            raise NotFoundError("Reminder occurrence not found.")
        if occ.patient_id != patient_id:
            raise ForbiddenError("Occurrence belongs to another patient.")

        patient = await uow.session.get(Patient, occ.patient_id)
        item = await uow.session.get(PlanItem, occ.plan_item_id)
        if patient is None or item is None:
            raise NotFoundError("Patient or plan item not found.")
        if patient.status == "withdrawn":
            raise ConsentRequiredError("Consent withdrawn.")
        if occ.status in TERMINAL_STATUSES:
            return RecordActionResult(occurrence_id, False, occ.status, "reminder_already_closed")

        if action in ("taken", "skipped"):
            inserted = await insert_adherence_event(
                uow.session,
                occ=occ,
                action=action,
                idempotency_key=f"occ:{occurrence_id.hex}:terminal",
                source=source,
                now=now,
            )
            if not inserted:
                return RecordActionResult(
                    occurrence_id, False, occ.status, "reminder_already_closed"
                )
            occ.status, occ.closed_at = action, now
            append_event_log(
                uow.session,
                now=now,
                actor_type="patient",
                patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
                event_type="adherence_recorded",
                payload={"occurrence_id": str(occurrence_id), "action": action, "source": source},
            )
            if action == "skipped":
                e_ids, nudge_oid, doc_oids = await evaluate_adherence_in_tx(
                    uow.session,
                    patient=patient,
                    plan_item=item,
                    occurrence_id=occurrence_id,
                    now=now,
                    base_url=base_url,
                )
                esc_ids.extend(e_ids)
                if nudge_oid is not None:
                    outbox_ids.append(nudge_oid)
                outbox_ids.extend(doc_oids)
            await uow.commit()
            if action == "taken":
                msg_key = (
                    "reminder_marked_taken" if item.kind == "medication" else "reminder_marked_done"
                )
            else:
                msg_key = "reminder_marked_skipped"
            final_status = action
        else:
            max_snoozes = get_int(item.remind_policy, "max_snoozes", 0)
            snooze_minutes = get_int(item.remind_policy, "snooze_minutes", 15)
            if occ.status == "snoozed":
                return RecordActionResult(
                    occurrence_id,
                    False,
                    occ.status,
                    "reminder_snoozed",
                    occ.next_send_at,
                    snooze_minutes,
                )
            new_next = now + timedelta(minutes=snooze_minutes)
            if occ.snooze_count >= max_snoozes or new_next >= occ.window_end:
                return RecordActionResult(occurrence_id, False, occ.status, "reminder_snooze_limit")
            occ.snooze_count += 1
            occ.status, occ.next_send_at = "snoozed", new_next
            await insert_adherence_event(
                uow.session,
                occ=occ,
                action="snoozed",
                idempotency_key=f"occ:{occurrence_id.hex}:snooze:{occ.snooze_count}",
                source=source,
                now=now,
            )
            append_event_log(
                uow.session,
                now=now,
                actor_type="patient",
                patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
                event_type="reminder_snoozed",
                payload={"occurrence_id": str(occurrence_id), "snooze_count": occ.snooze_count},
            )
            await uow.commit()
            msg_key, final_status, snooze_next, snooze_min = (
                "reminder_snoozed",
                "snoozed",
                new_next,
                snooze_minutes,
            )

    await dispatch_outboxes(dispatcher, outbox_ids)
    if dispatcher is not None and snooze_next is not None:
        await safe_dispatch(
            dispatcher.schedule_send_reminder(occurrence_id, snooze_next),
            task_name="send_reminder",
        )
    return RecordActionResult(
        occurrence_id,
        True,
        final_status,
        msg_key,
        snooze_next,
        snooze_min,
        tuple(esc_ids),
        tuple(outbox_ids),
    )


async def close_expired_window(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    occurrence_id: OccurrenceId,
    *,
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> CloseWindowResult:
    """Закрывает истёкшее окно напоминания как missed и запускает проверку эскалаций."""
    now = clock.now()
    async with uow_factory() as uow:
        occ = await lock_occurrence(uow.session, occurrence_id)
        if occ is None:
            return CloseWindowResult(occurrence_id, False, None)
        patient = await uow.session.get(Patient, occ.patient_id)
        item = await uow.session.get(PlanItem, occ.plan_item_id)
        if patient is None or item is None:
            return CloseWindowResult(occurrence_id, False, occ.status)
        closed, esc_ids, outbox_ids = await close_window_in_tx(
            uow.session,
            occ=occ,
            patient=patient,
            plan_item=item,
            now=now,
            base_url=base_url,
        )
        final_status = occ.status
        if closed:
            await uow.commit()

    if closed:
        await dispatch_outboxes(dispatcher, outbox_ids)
    return CloseWindowResult(occurrence_id, closed, final_status, tuple(esc_ids), tuple(outbox_ids))


__all__ = [
    "TERMINAL_STATUSES",
    "CloseWindowResult",
    "DispatchOutcome",
    "DispatchReminderResult",
    "MaterializeResult",
    "RecordActionResult",
    "close_expired_window",
    "dispatch_due_reminder",
    "materialize_all",
    "record_patient_action",
]
