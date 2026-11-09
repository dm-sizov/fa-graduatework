from __future__ import annotations

import math
from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from application.uow import UnitOfWorkFactory
from domain import ids
from domain.metrics import compute_adherence_rate
from i18n import pluralize_ru, t
from infrastructure.clock import Clock
from infrastructure.db import models as m


async def get_patient_plan_text(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, patient_id: ids.PatientId
) -> str:
    """Формирует текст ближайшего расписания плана лечения по настройкам приватности."""
    now = clock.now()
    async with uow_factory() as uow:
        s, ro = uow.session, m.ReminderOccurrence
        pat = await s.get(m.Patient, patient_id)
        if pat is None:
            return t("plan_empty")
        pl = m.Plan
        plan = await s.scalar(
            select(pl).where(
                pl.patient_id == pat.id,
                pl.status.in_(("active", "paused")),
                pl.current_version_id.is_not(None),
            )
        )
        if plan is None or plan.current_version_id is None:
            return t("plan_empty")
        item_q = select(m.PlanItem).where(m.PlanItem.plan_version_id == plan.current_version_id)
        items = list((await s.scalars(item_q)).all())
        if not items:
            return t("plan_empty")
        occ_q = (
            select(ro)
            .where(
                ro.patient_id == pat.id,
                ro.status.in_(("scheduled", "snoozed", "sent")),
                ro.window_end >= now,
                ro.due_at <= now + timedelta(hours=48),
            )
            .order_by(ro.due_at.asc())
            .limit(20)
        )
        upcoming = list((await s.scalars(occ_q)).all())
        tz, show_names = ZoneInfo(pat.timezone), pat.show_medication_names
        items_by_id, lines = {item.id: item for item in items}, [t("plan_header")]
        if upcoming:
            for occ in upcoming:
                item = items_by_id.get(occ.plan_item_id)
                label = item.title if (show_names and item is not None) else "Действие по плану"
                lines.append(f"• {occ.due_at.astimezone(tz).strftime('%d.%m %H:%M')}: {label}")
            return "\n".join(lines)
        for item in items:
            label = item.title if show_names else "Действие по плану"
            raw_t = item.schedule.get("times")
            times = [x for x in raw_t if isinstance(x, str)] if isinstance(raw_t, list) else []
            if times:
                prefix = f"{', '.join(times)}: "
            elif isinstance(item.schedule.get("interval_hours"), int):
                interval = item.schedule["interval_hours"]
                anchor = item.schedule.get("anchor_time")
                anchor_s = f", с {anchor}" if isinstance(anchor, str) and anchor else ""
                every = "каждый час" if interval == 1 else f"каждые {interval} ч"
                prefix = f"{every}{anchor_s}: "
            else:
                prefix = ""
            lines.append(f"• {prefix}{label}")
    return "\n".join(lines)


def format_metric_number(value: object) -> str:
    """Форматирует числовое значение показателя без суффикса .0 для целых float."""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        return f"{value:g}"
    return str(value)


def format_metric_unit(value: float, unit: str) -> str:
    """Склоняет единицу измерения «баллы» по правилам русского языка."""
    if unit.strip().casefold() != "баллы":
        return unit
    if math.isfinite(value) and value.is_integer():
        return pluralize_ru(int(value), "балл", "балла", "баллов")
    return "балла"


def _format_rate(rate: float | None) -> str:
    if rate is None:
        return "пока нет отметок"
    return f"{round(max(0.0, min(1.0, rate)) * 100)}%"


async def get_patient_progress_text(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, patient_id: ids.PatientId
) -> str:
    """Формирует сводку соблюдения плана за 7 и 30 дней, серию приёмов и последние показатели."""
    now = clock.now()
    since_30 = now - timedelta(days=30)
    since_7 = now - timedelta(days=7)
    async with uow_factory() as uow:
        pat = await uow.session.get(m.Patient, patient_id)
        if pat is None:
            return t("progress_empty")
        tz = ZoneInfo(pat.timezone)
        closed_rows = list(
            (
                await uow.session.scalars(
                    select(m.ReminderOccurrence)
                    .where(
                        m.ReminderOccurrence.patient_id == pat.id,
                        m.ReminderOccurrence.status.in_(("taken", "skipped", "missed")),
                    )
                    .order_by(m.ReminderOccurrence.due_at.desc(), m.ReminderOccurrence.id.desc())
                    .limit(200)
                )
            ).all()
        )
        metric_rows = list(
            (
                await uow.session.execute(
                    select(m.MetricEntry, m.MetricDef)
                    .join(m.MetricDef, m.MetricEntry.metric_def_id == m.MetricDef.id)
                    .where(m.MetricEntry.patient_id == pat.id)
                    .order_by(m.MetricEntry.measured_at.desc(), m.MetricEntry.id.desc())
                    .limit(5)
                )
            ).all()
        )

        rows_30 = [r for r in closed_rows if r.due_at >= since_30]
        rows_7 = [r for r in closed_rows if r.due_at >= since_7]
        if not rows_30 and not metric_rows:
            return t("progress_empty")

        rate_7 = compute_adherence_rate(
            taken=sum(1 for r in rows_7 if r.status == "taken"),
            skipped=sum(1 for r in rows_7 if r.status == "skipped"),
            missed=sum(1 for r in rows_7 if r.status == "missed"),
        )
        rate_30 = compute_adherence_rate(
            taken=sum(1 for r in rows_30 if r.status == "taken"),
            skipped=sum(1 for r in rows_30 if r.status == "skipped"),
            missed=sum(1 for r in rows_30 if r.status == "missed"),
        )
        streak = 0
        for r in closed_rows:
            if r.status == "taken":
                streak += 1
            else:
                break

        streak_word = pluralize_ru(streak, "отметка", "отметки", "отметок")
        lines = [
            t("progress_header"),
            f"• Соблюдение за 7 дней: {_format_rate(rate_7)}",
            f"• Соблюдение за 30 дней: {_format_rate(rate_30)}",
            f"• Текущая серия без пропусков: {streak} {streak_word}",
        ]
        if metric_rows:
            lines.append("")
            lines.append("Последние показатели:")
            for entry, mdef in metric_rows:
                ts = entry.measured_at.astimezone(tz).strftime("%d.%m %H:%M")
                val_s = format_metric_number(entry.value)
                unit_s = format_metric_unit(entry.value, mdef.unit)
                lines.append(f"• {ts} — {mdef.title}: {val_s} {unit_s}")
        return "\n".join(lines)
