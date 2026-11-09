from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import append_event_log, safe_dispatch
from application.dialog._state import DialogReply, clear_dialog_state, upsert_dialog_state
from application.ports import InlineButton, TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain import ids
from i18n import t
from infrastructure.clock import Clock
from infrastructure.db import models as m

BOT_TIMEZONES: tuple[tuple[str, str], ...] = (
    ("Europe/Moscow", "Москва (UTC+3)"),
    ("Europe/Kaliningrad", "Калининград (UTC+2)"),
    ("Europe/Samara", "Самара (UTC+4)"),
    ("Asia/Yekaterinburg", "Екатеринбург (UTC+5)"),
    ("Asia/Omsk", "Омск (UTC+6)"),
    ("Asia/Krasnoyarsk", "Красноярск (UTC+7)"),
    ("Asia/Irkutsk", "Иркутск (UTC+8)"),
    ("Asia/Yakutsk", "Якутск (UTC+9)"),
    ("Asia/Vladivostok", "Владивосток (UTC+10)"),
    ("UTC", "UTC (UTC+0)"),
)

BOT_TIMEZONES_MAP: dict[str, str] = dict(BOT_TIMEZONES)
_QUIET_PART_RE: re.Pattern[str] = re.compile(r"^(?:[01]?\d|2[0-3]):[0-5]\d$")


class _RecalculateOccurrencesFn(Protocol):
    async def __call__(
        self,
        session: AsyncSession,
        *,
        patient: m.Patient,
        now: datetime,
        timezone_changed: bool,
        quiet_hours_changed: bool,
        horizon_days: int = 7,
    ) -> tuple[tuple[ids.OccurrenceId, datetime, datetime], ...]: ...


async def get_settings_reply(
    uow_factory: UnitOfWorkFactory,
    *,
    patient_id: ids.PatientId,
    edit_message: bool = False,
) -> DialogReply:
    """Формирует экран настроек приватности и уведомлений пациента."""
    async with uow_factory() as uow:
        pat = await uow.session.get(m.Patient, patient_id)
        if pat is None:
            return DialogReply(text=t("error_not_registered"))
        show_names, tz_name, qh = pat.show_medication_names, pat.timezone, pat.quiet_hours
    quiet = "выключены"
    if isinstance(qh, Mapping) and "start" in qh and "end" in qh:
        quiet = f"{qh['start']}-{qh['end']}"
    btn_k, cb = (
        ("btn_med_names_hide", "s:med:0") if show_names else ("btn_med_names_show", "s:med:1")
    )
    tz_label = BOT_TIMEZONES_MAP.get(tz_name, tz_name)
    text = t(
        "settings_menu",
        med_names_status="включено" if show_names else "выключено",
        timezone=tz_label,
        quiet_hours=quiet,
    )
    buttons = (
        (InlineButton(t(btn_k), cb),),
        (
            InlineButton(t("btn_quiet_hours"), "s:qh"),
            InlineButton(t("btn_timezone"), "s:tz"),
        ),
    )
    return DialogReply(text=text, buttons=buttons, edit_message=edit_message)


def get_quiet_hours_menu_reply() -> DialogReply:
    buttons = (
        (
            InlineButton(t("btn_quiet_22_08"), "s:q:2208"),
            InlineButton(t("btn_quiet_23_07"), "s:q:2307"),
        ),
        (
            InlineButton(t("btn_quiet_off"), "s:q:off"),
            InlineButton(t("btn_quiet_custom"), "s:q:cust"),
        ),
        (InlineButton(t("btn_back"), "s:back"),),
    )
    return DialogReply(text=t("settings_quiet_prompt"), buttons=buttons, edit_message=True)


def get_timezone_menu_reply() -> DialogReply:
    tz_buttons = [InlineButton(label, f"s:t:{idx}") for idx, (_, label) in enumerate(BOT_TIMEZONES)]
    rows = [tuple(tz_buttons[i : i + 2]) for i in range(0, len(tz_buttons), 2)]
    rows.append((InlineButton(t("btn_back"), "s:back"),))
    return DialogReply(text=t("settings_tz_prompt"), buttons=tuple(rows), edit_message=True)


def _parse_quiet_hours_range(raw: str) -> tuple[str, str] | None:
    norm = raw.strip().replace("\u2013", "-").replace("\u2014", "-")
    parts = norm.split("-")
    if len(parts) != 2:
        return None
    start_raw, end_raw = parts[0].strip(), parts[1].strip()
    if _QUIET_PART_RE.fullmatch(start_raw) is None or _QUIET_PART_RE.fullmatch(end_raw) is None:
        return None
    sh, sm = start_raw.split(":")
    eh, em = end_raw.split(":")
    start_norm = f"{int(sh):02d}:{sm}"
    end_norm = f"{int(eh):02d}:{em}"
    if start_norm == end_norm:
        return None
    return (start_norm, end_norm)


async def _apply_patient_schedule_setting(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    recalculate_fn: _RecalculateOccurrencesFn,
    new_quiet_hours: dict[str, object] | None = None,
    update_quiet_hours: bool = False,
    new_timezone: str | None = None,
    dispatcher: TaskDispatcher | None = None,
) -> bool:
    now = clock.now()
    tz_changed = False
    qh_changed = False
    async with uow_factory() as uow:
        pat = await uow.session.scalar(
            select(m.Patient).where(m.Patient.id == patient_id).with_for_update()
        )
        if pat is None:
            return False
        if update_quiet_hours and pat.quiet_hours != new_quiet_hours:
            pat.quiet_hours = new_quiet_hours
            qh_changed = True
        if new_timezone is not None and pat.timezone != new_timezone:
            pat.timezone = new_timezone
            tz_changed = True
        rescheduled = await recalculate_fn(
            uow.session,
            patient=pat,
            now=now,
            timezone_changed=tz_changed,
            quiet_hours_changed=qh_changed,
        )
        payload: dict[str, object] = {}
        if update_quiet_hours:
            payload["quiet_hours"] = new_quiet_hours
        if new_timezone is not None:
            payload["timezone"] = new_timezone
        append_event_log(
            uow.session,
            now=now,
            actor_type="patient",
            patient_pseudo_id=ids.PatientPseudoId(pat.pseudo_id),
            event_type="patient_settings_updated",
            payload=payload,
        )
        await uow.commit()

    if dispatcher is not None:
        for occ_id, next_send_at, window_end in rescheduled:
            await safe_dispatch(
                dispatcher.schedule_send_reminder(occ_id, next_send_at),
                task_name="send_reminder",
            )
            if tz_changed:
                await safe_dispatch(
                    dispatcher.schedule_close_window(occ_id, window_end),
                    task_name="close_window",
                )
    return True


async def apply_quiet_hours_preset(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    preset: Literal["2208", "2307", "off"],
    dispatcher: TaskDispatcher | None = None,
    recalculate_fn: _RecalculateOccurrencesFn,
) -> DialogReply:
    """Применяет пресет тихих часов и пересчитывает будущие напоминания."""
    qh_map: dict[Literal["2208", "2307", "off"], tuple[dict[str, object] | None, str]] = {
        "2208": ({"start": "22:00", "end": "08:00"}, "22:00-08:00"),
        "2307": ({"start": "23:00", "end": "07:00"}, "23:00-07:00"),
        "off": (None, "выключены"),
    }
    new_qh, label = qh_map[preset]
    ok = await _apply_patient_schedule_setting(
        uow_factory,
        clock,
        patient_id=patient_id,
        recalculate_fn=recalculate_fn,
        new_quiet_hours=new_qh,
        update_quiet_hours=True,
        dispatcher=dispatcher,
    )
    if not ok:
        return DialogReply(text=t("error_not_registered"))
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    return DialogReply(text=t("settings_quiet_updated", quiet_hours=label), edit_message=True)


async def start_custom_quiet_hours_flow(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, patient_id: ids.PatientId
) -> DialogReply:
    await upsert_dialog_state(
        uow_factory,
        clock,
        patient_id=patient_id,
        flow="settings_qh",
        step="await_range",
        data={},
    )
    return DialogReply(
        text=t("settings_quiet_custom_prompt"),
        buttons=((InlineButton(t("btn_cancel"), "p:cancel"),),),
    )


async def handle_custom_quiet_hours_text(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    text: str,
    dispatcher: TaskDispatcher | None = None,
    recalculate_fn: _RecalculateOccurrencesFn,
) -> DialogReply:
    """Валидирует ручной интервал тихих часов, сохраняет диапазон и пересчитывает слоты."""
    if text.strip().lower() in ("отмена", "/cancel"):
        await clear_dialog_state(uow_factory, patient_id=patient_id)
        return DialogReply(text=t("action_cancelled"))
    parsed = _parse_quiet_hours_range(text)
    if parsed is None:
        return DialogReply(
            text=t("settings_quiet_invalid"),
            buttons=((InlineButton(t("btn_cancel"), "p:cancel"),),),
        )
    start_str, end_str = parsed
    ok = await _apply_patient_schedule_setting(
        uow_factory,
        clock,
        patient_id=patient_id,
        recalculate_fn=recalculate_fn,
        new_quiet_hours={"start": start_str, "end": end_str},
        update_quiet_hours=True,
        dispatcher=dispatcher,
    )
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    if not ok:
        return DialogReply(text=t("error_not_registered"))
    return DialogReply(text=t("settings_quiet_updated", quiet_hours=f"{start_str}-{end_str}"))


async def apply_timezone_selection(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    tz_idx: int,
    dispatcher: TaskDispatcher | None = None,
    recalculate_fn: _RecalculateOccurrencesFn,
) -> DialogReply:
    """Обновляет часовой пояс пациента и пересчитывает будущие напоминания."""
    if not (0 <= tz_idx < len(BOT_TIMEZONES)):
        return DialogReply(text=t("action_cancelled"))
    tz_iana, tz_label = BOT_TIMEZONES[tz_idx]
    ZoneInfo(tz_iana)
    ok = await _apply_patient_schedule_setting(
        uow_factory,
        clock,
        patient_id=patient_id,
        recalculate_fn=recalculate_fn,
        new_timezone=tz_iana,
        dispatcher=dispatcher,
    )
    if not ok:
        return DialogReply(text=t("error_not_registered"))
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    return DialogReply(text=t("settings_tz_updated", timezone=tz_label), edit_message=True)
