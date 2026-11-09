from __future__ import annotations

from typing import Literal
from uuid import UUID

from sqlalchemy import select

from application import consultations as cons, triage as tri
from application.dialog import _checkin_helpers as ch, service as ds
from application.ports import InlineButton, TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain import ids
from domain.errors import InvalidStateTransitionError, ValidationError
from domain.protocol import schema as ps
from domain.triage import detect_red_flags
from i18n import t
from infrastructure import storage as st
from infrastructure.clock import Clock
from infrastructure.db import models as m


async def check_red_flag_text(
    uow_factory: UnitOfWorkFactory, *, patient_id: ids.PatientId | None, text: str
) -> tuple[bool, str | None]:
    """Проверяет текст на системные и протокольные красные флаги без побочных эффектов."""
    keywords: tuple[str, ...] = ()
    if patient_id is not None:
        async with uow_factory() as uow:
            pv = await ch.load_active_plan_version(uow.session, patient_id)
            if pv is not None:
                keywords = tuple(pv.red_flag_keywords)
    rf = detect_red_flags(text, protocol_keywords=keywords)
    return (rf.matched, (rf.message_key or "urgent_default") if rf.matched else None)


async def handle_red_flag_preemption(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId | None,
    patient_status: str | None,
    text: str,
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> str:
    """Прерывает активный диалог при красном флаге и возвращает экстренное сообщение."""
    if patient_id is not None:
        await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
    if patient_id is not None and patient_status not in (None, "invited", "withdrawn"):
        res = await tri.handle_free_text(
            uow_factory,
            clock,
            patient_id=patient_id,
            text=text,
            base_url=base_url,
            dispatcher=dispatcher,
        )
        return res.response_text
    rf = detect_red_flags(text)
    return t(rf.message_key or "urgent_default")


async def start_checkin_flow(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    mode: Literal["checkin", "visit"],
) -> ds.DialogReply:
    """Запускает пошаговый опрос самочувствия или оценки необходимости визита."""
    await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
    async with uow_factory() as uow:
        pv = await ch.load_active_plan_version(uow.session, patient_id)
        if pv is None:
            return ds.DialogReply(text=t("checkin_none"))
        q = (
            select(m.CheckinDef)
            .where(m.CheckinDef.plan_version_id == pv.id)
            .order_by(m.CheckinDef.slug.asc())
        )
        cdefs = [row for row in (await uow.session.scalars(q)).all() if row.questions]
        if not cdefs:
            return ds.DialogReply(text=t("checkin_none"))
        if len(cdefs) == 1:
            cdef = cdefs[0]
            questions = [ps.QuestionSpec.model_validate(item) for item in cdef.questions]
            cdef_id, title = ids.CheckinDefId(cdef.id), cdef.title
            checkin_items: list[tuple[str, str]] = []
        else:
            checkin_items = [(str(row.id), row.title) for row in cdefs]
            cdef_id = None
            title = ""
            questions = []

    if checkin_items:
        await ds.upsert_dialog_state(
            uow_factory,
            clock,
            patient_id=patient_id,
            flow=f"{mode}_select",
            step="select",
            data={"mode": mode, "checkin_ids": [cid for cid, _ in checkin_items]},
        )
        buttons = (
            *tuple(
                (InlineButton(c_title, f"cs:{i}"),) for i, (_, c_title) in enumerate(checkin_items)
            ),
            (InlineButton(t("btn_cancel"), "p:cancel"),),
        )
        return ds.DialogReply(text=t("checkin_select_prompt"), buttons=buttons)

    if cdef_id is None:
        return ds.DialogReply(text=t("checkin_none"))
    await ds.upsert_dialog_state(
        uow_factory,
        clock,
        patient_id=patient_id,
        flow=mode,
        step="q:0",
        data={"checkin_def_id": str(cdef_id), "q_idx": 0, "answers": {}},
    )
    header = t("visit_triage_start") if mode == "visit" else t("checkin_start", title=title)
    return ch.render_question_reply(header, 0, questions[0])


async def select_checkin_callback(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    checkin_idx: int,
) -> ds.DialogReply:
    """Выбирает опрос плана по индексу и запускает прохождение от первого вопроса."""
    active = await ds.get_active_dialog(uow_factory, clock, patient_id=patient_id)
    if active is None or active[0] not in ("checkin_select", "visit_select"):
        return ds.DialogReply(text=t("action_cancelled"))
    raw_mode = active[2].get("mode")
    mode: Literal["checkin", "visit"] = "visit" if raw_mode == "visit" else "checkin"
    raw_ids = active[2].get("checkin_ids")
    if not isinstance(raw_ids, list) or not (0 <= checkin_idx < len(raw_ids)):
        return ds.DialogReply(text=t("action_cancelled"))
    raw_id = raw_ids[checkin_idx]
    if not isinstance(raw_id, str):
        return ds.DialogReply(text=t("action_cancelled"))
    try:
        cdef_id = ids.CheckinDefId(UUID(raw_id))
    except ValueError:
        return ds.DialogReply(text=t("action_cancelled"))
    async with uow_factory() as uow:
        cdef = await uow.session.get(m.CheckinDef, cdef_id)
        if cdef is None or not cdef.questions:
            return ds.DialogReply(text=t("checkin_none"))
        questions = [ps.QuestionSpec.model_validate(item) for item in cdef.questions]
        title = cdef.title
    await ds.upsert_dialog_state(
        uow_factory,
        clock,
        patient_id=patient_id,
        flow=mode,
        step="q:0",
        data={"checkin_def_id": str(cdef_id), "q_idx": 0, "answers": {}},
    )
    header = t("visit_triage_start") if mode == "visit" else t("checkin_start", title=title)
    return ch.render_question_reply(header, 0, questions[0], edit_message=True)


async def handle_checkin_callback(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    question_idx: int,
    option_idx: int,
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> ds.DialogReply:
    """Обрабатывает выбор варианта ответа кнопкой в опросе самочувствия или визита."""
    ctx = await ch.load_checkin_context(uow_factory, clock, patient_id)
    if ctx is None:
        return ds.DialogReply(text=t("action_cancelled"))
    if ctx[2] != question_idx:
        return ds.DialogReply(
            text="Этот вопрос уже отвечен, выберите ответ на текущий вопрос ниже."
        )
    ok, value = ch.parse_checkin_callback_value(ctx[3][ctx[2]], option_idx)
    if not ok:
        return ds.DialogReply(text=t("checkin_invalid_answer"))
    return await ch.advance_checkin(
        uow_factory,
        clock,
        patient_id=patient_id,
        ctx=ctx,
        value=value,
        base_url=base_url,
        dispatcher=dispatcher,
        edit_message=True,
    )


async def handle_checkin_text(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    text: str,
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> ds.DialogReply:
    if text.strip().lower() in ("отмена", "/cancel"):
        await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
        return ds.DialogReply(text=t("action_cancelled"))
    ctx = await ch.load_checkin_context(uow_factory, clock, patient_id)
    if ctx is None:
        return ds.DialogReply(text=t("action_cancelled"))
    ok, parsed = ch.parse_checkin_text_value(ctx[3][ctx[2]], text)
    if not ok:
        return ds.DialogReply(text=t("checkin_invalid_answer"))
    return await ch.advance_checkin(
        uow_factory,
        clock,
        patient_id=patient_id,
        ctx=ctx,
        value=parsed,
        base_url=base_url,
        dispatcher=dispatcher,
    )


async def start_metrics_flow(
    uow_factory: UnitOfWorkFactory, *, patient_id: ids.PatientId
) -> ds.DialogReply:
    mdefs = await ch.load_metric_defs(uow_factory, patient_id)
    if not mdefs:
        return ds.DialogReply(text=t("metrics_none"))
    buttons = (
        *tuple((InlineButton(f"{md.title} ({md.unit})", f"m:{i}"),) for i, md in enumerate(mdefs)),
        (InlineButton(t("btn_cancel"), "p:cancel"),),
    )
    return ds.DialogReply(text=t("metrics_select_prompt"), buttons=buttons)


async def select_metric_callback(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, patient_id: ids.PatientId, metric_idx: int
) -> ds.DialogReply:
    return await ch.select_metric_reply(
        uow_factory, clock, patient_id=patient_id, metric_idx=metric_idx
    )


async def handle_metric_value_text(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    text: str,
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> ds.DialogReply:
    """Проверяет числовое значение показателя, сохраняет запись и запускает триаж."""
    if text.strip().lower() in ("отмена", "/cancel"):
        await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
        return ds.DialogReply(text=t("action_cancelled"))
    return await ch.record_metric_text_reply(
        uow_factory,
        clock,
        patient_id=patient_id,
        text=text,
        base_url=base_url,
        dispatcher=dispatcher,
    )


async def get_faq_menu(
    uow_factory: UnitOfWorkFactory, *, patient_id: ids.PatientId
) -> ds.DialogReply:
    entries = await ch.load_faq_entries(uow_factory, patient_id)
    if not entries:
        return ds.DialogReply(text=t("faq_empty"))
    buttons = tuple((InlineButton(title, f"f:{i}"),) for i, (title, _) in enumerate(entries))
    return ds.DialogReply(text=t("faq_select_prompt"), buttons=buttons)


async def get_faq_entry(
    uow_factory: UnitOfWorkFactory, *, patient_id: ids.PatientId, faq_idx: int
) -> ds.DialogReply:
    entries = await ch.load_faq_entries(uow_factory, patient_id)
    if not (0 <= faq_idx < len(entries)):
        return ds.DialogReply(text=t("faq_empty"))
    title, body = entries[faq_idx]
    return ds.DialogReply(text=f"{title}\n\n{body}")


async def start_ask_flow(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, patient_id: ids.PatientId
) -> ds.DialogReply:
    aid = await cons.find_active_consultation(uow_factory, patient_id=patient_id)
    await ds.upsert_dialog_state(
        uow_factory,
        clock,
        patient_id=patient_id,
        flow="consultation",
        step="await_message",
        data={"consultation_id": str(aid) if aid is not None else None},
        ttl_minutes=ds.ASK_TTL_MINUTES,
    )
    return ds.DialogReply(
        text=t("consultation_prompt"),
        buttons=((InlineButton(t("btn_cancel"), "p:cancel"),),),
    )


async def handle_consultation_confirm(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    action: Literal["open", "cancel"],
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> ds.DialogReply:
    """Подтверждает или отменяет отправку сообщения врачу после FAQ-fallback."""
    if action == "cancel":
        await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
        return ds.DialogReply(text=t("action_cancelled"), edit_message=True)
    active = await ds.get_active_dialog(uow_factory, clock, patient_id=patient_id)
    pending = (
        active[2].get("pending_text") if active and active[0] == "consultation_confirm" else None
    )
    await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
    if isinstance(pending, str) and pending.strip():
        await cons.open_consultation(
            uow_factory,
            clock,
            patient_id=patient_id,
            source="faq_fallback",
            initial_text=pending.strip(),
            base_url=base_url,
            dispatcher=dispatcher,
        )
        return ds.DialogReply(text=t("consultation_created"))
    return await start_ask_flow(uow_factory, clock, patient_id=patient_id)


async def handle_consultation_photo(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    data: bytes,
    caption: str | None,
    storage: st.AttachmentStorage,
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> ds.DialogReply:
    """Прикрепляет фотографию пациента к активной или новой консультации."""
    active = await ds.get_active_dialog(uow_factory, clock, patient_id=patient_id)
    if active is not None and active[0] != "consultation":
        return ds.DialogReply(
            text="Сначала завершите текущее действие или нажмите /cancel, затем отправьте фото."
        )
    mime = st.detect_image_mime(data)
    if not data or len(data) > st.MAX_ATTACHMENT_BYTES or mime is None:
        return ds.DialogReply(text=t("consultation_attachment_invalid"))
    cid = await cons.find_active_consultation(uow_factory, patient_id=patient_id)
    try:
        if cid is not None:
            try:
                await cons.add_patient_message(
                    uow_factory,
                    clock,
                    patient_id=patient_id,
                    consultation_id=cid,
                    body=caption,
                    attachment=cons.AttachmentInput(data, mime),
                    storage=storage,
                )
                return ds.DialogReply(text=t("consultation_attachment_saved"))
            except InvalidStateTransitionError:
                cid = None
        opened = await cons.open_consultation(
            uow_factory,
            clock,
            patient_id=patient_id,
            source="button",
            initial_text=None,
            base_url=base_url,
            dispatcher=dispatcher,
        )
        await cons.add_patient_message(
            uow_factory,
            clock,
            patient_id=patient_id,
            consultation_id=opened.consultation_id,
            body=caption,
            attachment=cons.AttachmentInput(data, mime),
            storage=storage,
        )
    except (st.AttachmentSizeError, st.AttachmentMimeError):
        return ds.DialogReply(text=t("consultation_attachment_invalid"))
    except ValidationError as exc:
        key = (
            "consultation_attachment_limit"
            if exc.code == "ATTACHMENT_LIMIT_EXCEEDED"
            else "consultation_attachment_invalid"
        )
        return ds.DialogReply(text=t(key))
    return ds.DialogReply(text=t("consultation_attachment_saved"))


async def handle_consultation_or_free_text(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    text: str,
    base_url: str,
    dispatcher: TaskDispatcher | None = None,
) -> ds.DialogReply:
    """Направляет свободный текст в открытую консультацию или конвейер оценки и FAQ."""
    clean_text = text.strip()[: cons.MAX_MESSAGE_BODY_LEN]
    active = await ds.get_active_dialog(uow_factory, clock, patient_id=patient_id)
    if active is not None and active[0] == "consultation":
        cid = await cons.find_active_consultation(uow_factory, patient_id=patient_id)
        if cid is not None:
            try:
                await cons.add_patient_message(
                    uow_factory,
                    clock,
                    patient_id=patient_id,
                    consultation_id=cid,
                    body=clean_text,
                )
            except InvalidStateTransitionError:
                cid = None
        if cid is None:
            opened = await cons.open_consultation(
                uow_factory,
                clock,
                patient_id=patient_id,
                source="button",
                initial_text=clean_text,
                base_url=base_url,
                dispatcher=dispatcher,
            )
            cid = opened.consultation_id
        await ds.clear_dialog_state(uow_factory, patient_id=patient_id)
        return ds.DialogReply(text=t("consultation_created"))

    res = await tri.handle_free_text(
        uow_factory,
        clock,
        patient_id=patient_id,
        text=text,
        base_url=base_url,
        dispatcher=dispatcher,
    )
    if res.suggest_consultation:
        await ds.upsert_dialog_state(
            uow_factory,
            clock,
            patient_id=patient_id,
            flow="consultation_confirm",
            step="confirm",
            data={"pending_text": clean_text},
        )
        btns = (
            (
                InlineButton(t("btn_open_consultation"), "k:open"),
                InlineButton(t("btn_cancel"), "k:cancel"),
            ),
        )
        return ds.DialogReply(text=res.response_text, buttons=btns)
    return ds.DialogReply(text=res.response_text)


__all__ = [
    "check_red_flag_text",
    "get_faq_entry",
    "get_faq_menu",
    "handle_checkin_callback",
    "handle_checkin_text",
    "handle_consultation_confirm",
    "handle_consultation_or_free_text",
    "handle_consultation_photo",
    "handle_metric_value_text",
    "handle_red_flag_preemption",
    "select_checkin_callback",
    "select_metric_callback",
    "start_ask_flow",
    "start_checkin_flow",
    "start_metrics_flow",
]
