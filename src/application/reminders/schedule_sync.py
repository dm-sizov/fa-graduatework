from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from application.reminders._helpers import materialize_item_in_tx, parse_quiet_hours
from domain.ids import OccurrenceId
from domain.schedule import recompute_next_send_at
from infrastructure.db.models import (
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ReminderOccurrence,
)


async def recalculate_patient_occurrences_in_tx(
    session: AsyncSession,
    *,
    patient: Patient,
    now: datetime,
    timezone_changed: bool,
    quiet_hours_changed: bool,
    horizon_days: int = 7,
) -> tuple[tuple[OccurrenceId, datetime, datetime], ...]:
    """Смена пояса пересоздаёт будущие слоты, смена тихих часов сдвигает next_send_at на месте."""
    if not timezone_changed and not quiet_hours_changed:
        return ()

    pending_filter = (
        ReminderOccurrence.patient_id == patient.id,
        ReminderOccurrence.status == "scheduled",
        ReminderOccurrence.attempt == 0,
        or_(
            ReminderOccurrence.due_at > now,
            ReminderOccurrence.next_send_at > now,
        ),
    )
    quiet_hours = parse_quiet_hours(patient.quiet_hours)

    if timezone_changed:
        await session.execute(delete(ReminderOccurrence).where(*pending_filter))
        if patient.status != "active" or patient.deleted_at is not None:
            return ()
        plan = await session.scalar(
            select(Plan).where(
                Plan.patient_id == patient.id,
                Plan.status == "active",
                Plan.current_version_id.is_not(None),
            )
        )
        if plan is None or plan.current_version_id is None:
            return ()
        version = await session.get(PlanVersion, plan.current_version_id)
        if version is None:
            return ()
        items = (
            await session.scalars(select(PlanItem).where(PlanItem.plan_version_id == version.id))
        ).all()
        created: list[tuple[OccurrenceId, datetime, datetime]] = []
        for item in items:
            created.extend(
                await materialize_item_in_tx(
                    session,
                    patient=patient,
                    version=version,
                    item=item,
                    now=now,
                    horizon_days=horizon_days,
                    quiet_hours=quiet_hours,
                )
            )
        return tuple(created)

    rows = (
        await session.scalars(select(ReminderOccurrence).where(*pending_filter).with_for_update())
    ).all()
    rescheduled: list[tuple[OccurrenceId, datetime, datetime]] = []
    for occ in rows:
        new_next = max(
            recompute_next_send_at(
                due_at=occ.due_at,
                window_end=occ.window_end,
                quiet_hours=quiet_hours,
                timezone_name=patient.timezone,
            ),
            now,
        )
        if occ.next_send_at != new_next:
            occ.next_send_at = new_next
            rescheduled.append((OccurrenceId(occ.id), new_next, occ.window_end))
    return tuple(rescheduled)


__all__ = ["recalculate_patient_occurrences_in_tx"]
