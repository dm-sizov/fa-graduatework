from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from application import triage as tri
from application.dialog import service as ds
from application.dialog._progress import format_metric_number, format_metric_unit
from application.ports import InlineButton, TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain import ids
from domain.errors import NotFoundError, ValidationError
from domain.protocol import schema as ps
from i18n import t
from infrastructure.clock import Clock
from infrastructure.db import models as m

_BOOL_TRUE: frozenset[str] = frozenset({"да", "yes", "1", "true", "+"})
_BOOL_FALSE: frozenset[str] = frozenset({"нет", "no", "0", "false", "-"})

CheckinContext = tuple[str, ids.CheckinDefId, int, list[ps.QuestionSpec], dict[str, object]]


@dataclass(frozen=True, slots=True)
class MetricDefSnapshot:
    key: str
    title: str
    unit: str
    min_value: float
    max_value: float


async def load_active_plan_version(
    session: AsyncSession, patient_id: ids.PatientId
) -> m.PlanVersion | None:
    plan = await session.scalar(
        select(m.Plan).where(
            m.Plan.patient_id == patient_id,
            m.Plan.status.in_(("active", "paused")),
            m.Plan.current_version_id.is_not(None),
        )
    )
    if plan is None or plan.current_version_id is None:
        return None
    return await session.get(m.PlanVersion, plan.current_version_id)


async def load_metric_defs(
    uow_factory: UnitOfWorkFactory, patient_id: ids.PatientId
) -> list[MetricDefSnapshot]:
    async with uow_factory() as uow:
        pv = await load_active_plan_version(uow.session, patient_id)
        if pv is None:
            return []
        q = (
            select(m.MetricDef)
            .where(m.MetricDef.plan_version_id == pv.id)
            .order_by(m.MetricDef.key.asc())
        )
        rows = (await uow.session.scalars(q)).all()
        return [
            MetricDefSnapshot(
                key=row.key,
                title=row.title,
                unit=row.unit,
                min_value=row.min_value,
                max_value=row.max_value,
            )
            for row in rows
        ]


async def load_faq_entries(
    uow_factory: UnitOfWorkFactory, patient_id: ids.PatientId
) -> list[tuple[str, str]]:
    async with uow_factory() as uow:
        pv = await load_active_plan_version(uow.session, patient_id)
        if pv is None:
            return []
        entries: list[tuple[str, str]] = []
        for raw_faq in pv.faq_json:
            item = ps.FaqItemSpec.model_validate(raw_faq)
            entries.append((item.title, item.answer))
        for raw_card in pv.educational_cards_json:
            card = ps.EducationalCardSpec.model_validate(raw_card)
            entries.append((card.title, card.body))
        return entries


def render_question_reply(
    prefix_text: str | None,
    q_idx: int,
    q: ps.QuestionSpec,
    *,
    edit_message: bool = False,
) -> ds.DialogReply:
    text = f"{prefix_text}\n\n{q.text}" if prefix_text else q.text
    buttons: tuple[tuple[InlineButton, ...], ...] = ()
    if q.type is ps.QuestionType.BOOL:
        buttons = ((InlineButton("Да", f"q:{q_idx}:0"), InlineButton("Нет", f"q:{q_idx}:1")),)
    elif q.type is ps.QuestionType.CHOICE:
        buttons = tuple(
            (InlineButton(opt.label, f"q:{q_idx}:{i}"),) for i, opt in enumerate(q.options or ())
        )
    elif q.type is ps.QuestionType.SCALE and q.min is not None and q.max is not None:
        lo, hi = int(q.min), int(q.max)
        if 0 <= hi - lo <= 20:
            all_btns = [
                InlineButton(str(val), f"q:{q_idx}:{val - lo}") for val in range(lo, hi + 1)
            ]
            buttons = tuple(tuple(all_btns[i : i + 6]) for i in range(0, len(all_btns), 6))
    buttons = (*buttons, (InlineButton(t("btn_cancel"), "p:cancel"),))
    return ds.DialogReply(text=text, buttons=buttons, edit_message=edit_message)


def parse_checkin_callback_value(q: ps.QuestionSpec, option_idx: int) -> tuple[bool, object]:
    if q.type is ps.QuestionType.BOOL:
        return (True, option_idx == 0) if option_idx in (0, 1) else (False, None)
    if q.type is ps.QuestionType.CHOICE:
        opts = q.options or ()
        return (True, opts[option_idx].value) if 0 <= option_idx < len(opts) else (False, None)
    if q.type is ps.QuestionType.SCALE and q.min is not None and q.max is not None:
        val = int(q.min) + option_idx
        return (True, val) if int(q.min) <= val <= int(q.max) else (False, None)
    return (False, None)


def parse_checkin_text_value(q: ps.QuestionSpec, raw: str) -> tuple[bool, object]:
    clean = raw.strip()
    if not clean:
        return (False, None)
    if q.type is ps.QuestionType.NUMBER:
        try:
            val = float(clean.replace(",", "."))
        except ValueError:
            return (False, None)
        ok = (
            math.isfinite(val)
            and (q.min is None or val >= q.min)
            and (q.max is None or val <= q.max)
        )
        return (ok, val if ok else None)
    if q.type is ps.QuestionType.SCALE:
        try:
            ival = int(clean)
        except ValueError:
            return (False, None)
        ok = (q.min is None or ival >= int(q.min)) and (q.max is None or ival <= int(q.max))
        return (ok, ival if ok else None)
    if q.type is ps.QuestionType.TEXT:
        if len(clean) > 2000:
            return (False, None)
        return (True, clean)
    low = clean.lower()
    if q.type is ps.QuestionType.BOOL:
        if low in _BOOL_TRUE:
            return (True, True)
        return (True, False) if low in _BOOL_FALSE else (False, None)
    for opt in q.options or ():
        if low in (opt.value.lower(), opt.label.lower()):
            return (True, opt.value)
    return (False, None)


async def load_checkin_context(
    uow_factory: UnitOfWorkFactory, clock: Clock, patient_id: ids.PatientId
) -> CheckinContext | None:
    active = await ds.get_active_dialog(uow_factory, clock, patient_id=patient_id)
    if active is None or active[0] not in ("checkin", "visit"):
        return None
    flow, _, data = active
    raw_id, raw_idx, raw_ans = data.get("checkin_def_id"), data.get("q_idx"), data.get("answers")
    if (
        not isinstance(raw_id, str)
        or not isinstance(raw_idx, int)
        or isinstance(raw_idx, bool)
        or not isinstance(raw_ans, dict)
    ):
        return None
    try:
        cdef_id = ids.CheckinDefId(UUID(raw_id))
    except ValueError:
        return None
    async with uow_factory() as uow:
        cdef = await uow.session.get(m.CheckinDef, cdef_id)
        if cdef is None:
            return None
        questions = [ps.QuestionSpec.model_validate(q) for q in cdef.questions]
    return (
        (flow, cdef_id, raw_idx, questions, dict(raw_ans))
        if 0 <= raw_idx < len(questions)
        else None
    )


async def advance_checkin(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    ctx: CheckinContext,
    value: object,
    base_url: str,
    dispatcher: TaskDispatcher | None,
    edit_message: bool = False,
) -> ds.DialogReply:
    flow, cdef_id, q_idx, questions, answers = ctx
    answers[questions[q_idx].id] = value
    next_idx = q_idx + 1
    if next_idx < len(questions):
        data: dict[str, object] = {
            "checkin_def_id": str(cdef_id),
            "q_idx": next_idx,
            "answers": answers,
        }
        await ds.upsert_dialog_state(
            uow_factory, clock, patient_id=patient_id, flow=flow, step=f"q:{next_idx}", data=data
        )
        return render_question_reply(None, next_idx, questions[next_idx], edit_message=edit_message)

    await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
    trigger: Literal["checkin", "button"] = "button" if flow == "visit" else "checkin"
    try:
        routing = await tri.run_triage_and_route(
            uow_factory,
            clock,
            patient_id=patient_id,
            trigger=trigger,
            checkin_def_id=cdef_id,
            answers=answers,
            base_url=base_url,
            dispatcher=dispatcher,
        )
    except NotFoundError:
        return ds.DialogReply(text=t("action_cancelled"))
    if routing.level is ps.TriageLevel.URGENT:
        return ds.DialogReply(text=routing.patient_text)
    return ds.DialogReply(text=f"{t('checkin_completed')}\n\n{routing.patient_text}")


async def record_metric_text_reply(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    text: str,
    base_url: str,
    dispatcher: TaskDispatcher | None,
) -> ds.DialogReply:
    active = await ds.get_active_dialog(uow_factory, clock, patient_id=patient_id)
    if active is None or active[0] != "metric":
        return ds.DialogReply(text=t("action_cancelled"))
    d = active[2]
    m_key, title, unit = (
        str(d.get("metric_key", "")),
        str(d.get("title", "")),
        str(d.get("unit", "")),
    )
    raw_lo, raw_hi = d.get("min_value", ""), d.get("max_value", "")
    lo_s, hi_s = format_metric_number(raw_lo), format_metric_number(raw_hi)
    hi_unit = (
        format_metric_unit(float(raw_hi), unit)
        if isinstance(raw_hi, (int, float)) and not isinstance(raw_hi, bool)
        else unit
    )
    inv = ds.DialogReply(
        text=t("metrics_invalid_value", min_value=lo_s, max_value=hi_s, unit=hi_unit)
    )
    try:
        parsed = float(text.strip().replace(",", "."))
    except ValueError:
        return inv
    if not math.isfinite(parsed):
        return inv
    try:
        res = await tri.record_metric_and_triage(
            uow_factory,
            clock,
            patient_id=patient_id,
            metric_key=m_key,
            value=parsed,
            source="telegram",
            base_url=base_url,
            dispatcher=dispatcher,
        )
    except ValidationError:
        return inv
    except NotFoundError:
        await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
        return ds.DialogReply(text=t("action_cancelled"))
    await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
    if res.triage.level is ps.TriageLevel.URGENT:
        return ds.DialogReply(text=res.triage.patient_text)
    saved = t(
        "metrics_saved",
        title=title,
        value=format_metric_number(res.value),
        unit=format_metric_unit(res.value, unit),
    )
    return ds.DialogReply(text=f"{saved}\n\n{res.triage.patient_text}")


async def select_metric_reply(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, patient_id: ids.PatientId, metric_idx: int
) -> ds.DialogReply:
    mdefs = await load_metric_defs(uow_factory, patient_id)
    if not (0 <= metric_idx < len(mdefs)):
        return ds.DialogReply(text=t("action_cancelled"))
    md = mdefs[metric_idx]
    data: dict[str, object] = {
        "metric_key": md.key,
        "title": md.title,
        "unit": md.unit,
        "min_value": md.min_value,
        "max_value": md.max_value,
    }
    await ds.upsert_dialog_state(
        uow_factory, clock, patient_id=patient_id, flow="metric", step="await_value", data=data
    )
    prompt = t(
        "metrics_value_prompt",
        title=md.title,
        unit=md.unit,
        min_value=format_metric_number(md.min_value),
        max_value=format_metric_number(md.max_value),
    )
    return ds.DialogReply(
        text=prompt,
        buttons=((InlineButton(t("btn_cancel"), "p:cancel"),),),
    )
