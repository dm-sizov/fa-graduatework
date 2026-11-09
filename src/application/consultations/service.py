from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from application import audit
from application.escalations import service as _esc
from application.ports import OutboundMessage, TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain import errors, ids
from i18n import t
from infrastructure.clock import Clock
from infrastructure.db import models as m
from infrastructure.logging import get_logger
from infrastructure.storage import AttachmentPathError, AttachmentStorage, StorageError

logger = get_logger(__name__)
SlaCheckResult, check_consultation_sla_timeout = (
    _esc.SlaCheckResult,
    _esc.check_consultation_sla_timeout,
)
DEFAULT_CONSULTATION_SLA_HOURS: int = 4
MAX_ATTACHMENTS_PER_CONSULTATION: int = 3
MAX_MESSAGE_BODY_LEN: int = 4000
ConsultationSource = Literal["triage", "button", "faq_fallback", "dose_question"]
ConsultationOutcome = Literal["remote_resolved", "plan_changed", "visit_required"]
_VALID_SOURCES: frozenset[str] = frozenset({"triage", "button", "faq_fallback", "dose_question"})
OUTCOME_LABELS_RU: dict[ConsultationOutcome, str] = {
    "remote_resolved": "решено дистанционно",
    "plan_changed": "план лечения скорректирован",
    "visit_required": "требуется очный визит",
}


@dataclass(frozen=True, slots=True)
class AttachmentInput:
    data: bytes
    content_type: str


@dataclass(frozen=True, slots=True)
class OpenConsultationResult:
    consultation_id: ids.ConsultationId
    message_id: ids.ConsultationMessageId | None
    status: str
    sla_deadline_at: datetime | None
    outbox_ids: tuple[ids.OutboxId, ...]


@dataclass(frozen=True, slots=True)
class AddPatientMessageResult:
    consultation_id: ids.ConsultationId
    message_id: ids.ConsultationMessageId
    attachment_id: ids.ConsultationAttachmentId | None
    status: str


@dataclass(frozen=True, slots=True)
class AddDoctorReplyResult:
    consultation_id: ids.ConsultationId
    message_id: ids.ConsultationMessageId
    status: str
    first_response_at: datetime
    outbox_ids: tuple[ids.OutboxId, ...]


@dataclass(frozen=True, slots=True)
class CloseConsultationResult:
    consultation_id: ids.ConsultationId
    status: str
    outcome: ConsultationOutcome
    closed_at: datetime
    changed: bool
    outbox_ids: tuple[ids.OutboxId, ...]


def _clean_body(raw: str | None) -> str | None:
    cleaned = raw.strip() if raw is not None else ""
    if len(cleaned) > MAX_MESSAGE_BODY_LEN:
        raise errors.ValidationError(f"Message body exceeds {MAX_MESSAGE_BODY_LEN} characters.")
    return cleaned or None


def _require_patient(pat: m.Patient | None, ev: str) -> m.Patient:
    if pat is None:
        logger.warning(f"{ev}_patient_missing")
        raise errors.NotFoundError("Patient not found.")
    if pat.status == "withdrawn" or pat.deleted_at is not None:
        logger.info(f"{ev}_withdrawn", patient_pseudo_id=str(pat.pseudo_id))
        raise errors.ConsentRequiredError("Patient consent is withdrawn.")
    return pat


def _add_msg(
    s: AsyncSession, cid: UUID, auth: str, body: str, now: datetime
) -> ids.ConsultationMessageId:
    mid = ids.ConsultationMessageId(uuid4())
    msg = m.ConsultationMessage(id=mid, consultation_id=cid, author=auth, body=body, created_at=now)
    s.add(msg)
    return mid


def _log(
    s: AsyncSession,
    now: datetime,
    actor: tuple[str, UUID | None, UUID | None],
    ev: str,
    pl: dict[str, object],
) -> None:
    atype, aid, pseudo = actor
    pid = ids.PatientPseudoId(pseudo) if pseudo is not None else None
    audit.append_event_log(
        s, now=now, actor_type=atype, actor_id=aid, patient_pseudo_id=pid, event_type=ev, payload=pl
    )


async def _dispatch(dp: TaskDispatcher | None, oids: list[ids.OutboxId]) -> None:
    for oid in oids if dp is not None else ():
        if dp is not None:
            await audit.safe_dispatch(dp.enqueue_deliver_outbox(oid), task_name="deliver_outbox")


async def _lock_cons(
    s: AsyncSession, cid: ids.ConsultationId, owner: UUID, *, by_doc: bool, ev: str
) -> m.Consultation:
    cons = await s.scalar(select(m.Consultation).where(m.Consultation.id == cid).with_for_update())
    actual = (cons.doctor_id if by_doc else cons.patient_id) if cons is not None else None
    if cons is None or actual != owner:
        logger.warning(ev, consultation_id=str(cid))
        raise errors.NotFoundError("Consultation not found.")
    return cons


async def _finish_doc(
    s: AsyncSession,
    cons: m.Consultation,
    doc_id: ids.DoctorId,
    now: datetime,
    spec: tuple[str, str, str, str],
    pl: dict[str, object],
) -> list[ids.OutboxId]:
    text, key, ev, act = spec
    pat = await s.get(m.Patient, cons.patient_id)
    oids: list[ids.OutboxId] = []
    if pat and pat.status not in ("withdrawn", "unreachable") and pat.telegram_user_id is not None:
        msg = OutboundMessage(text=text)
        oid = await audit.insert_outbox_in_tx(
            s, recipient_type="patient", recipient_id=pat.id, message=msg, dedup_key=key, now=now
        )
        if oid is not None:
            oids.append(oid)
    _log(s, now, ("doctor", doc_id, pat.pseudo_id if pat is not None else None), ev, pl)
    da = audit.append_doctor_audit
    da(
        s,
        now=now,
        doctor_id=doc_id,
        actor_kind="doctor",
        action=act,
        entity="consultation",
        entity_id=cons.id,
    )
    return oids


async def find_active_consultation(
    uow_factory: UnitOfWorkFactory, *, patient_id: ids.PatientId
) -> ids.ConsultationId | None:
    async with uow_factory() as uow:
        q = select(m.Consultation.id).where(
            m.Consultation.patient_id == patient_id, m.Consultation.status != "closed"
        )
        rid = await uow.session.scalar(q.order_by(m.Consultation.created_at.desc()).limit(1))
        return ids.ConsultationId(rid) if rid is not None else None


async def open_consultation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    source: ConsultationSource = "button",
    initial_text: str | None = None,
    triage_session_id: ids.TriageSessionId | None = None,
    sla_hours: int = DEFAULT_CONSULTATION_SLA_HOURS,
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> OpenConsultationResult:
    """Открывает несрочную консультацию пациента и планирует контроль SLA."""
    if source not in _VALID_SOURCES:
        raise errors.ValidationError(f"Unsupported consultation source: {source!r}.")
    if isinstance(sla_hours, bool) or sla_hours < 1:
        raise errors.ValidationError("sla_hours must be an integer >= 1.")
    clean = _clean_body(initial_text) if initial_text is not None else None
    if initial_text is not None and clean is None:
        raise errors.ValidationError("Message body must not be empty.")
    now, cid = clock.now(), ids.ConsultationId(uuid4())
    sla, mid, oids = now + timedelta(hours=sla_hours), None, []

    async with uow_factory() as uow:
        s = uow.session
        pat_q = select(m.Patient).where(m.Patient.id == patient_id).with_for_update()
        pat = _require_patient(await s.scalar(pat_q), "cons_open")
        if triage_session_id is not None:
            ts = await s.get(m.TriageSession, triage_session_id)
            if ts is None or ts.patient_id != pat.id:
                logger.warning("cons_triage_missing", patient_pseudo_id=str(pat.pseudo_id))
                raise errors.NotFoundError("Triage session not found.")
        s.add(
            m.Consultation(
                id=cid,
                patient_id=pat.id,
                doctor_id=pat.doctor_id,
                status="queued",
                source=source,
                triage_session_id=triage_session_id,
                sla_deadline_at=sla,
                created_at=now,
            )
        )
        await uow.flush()
        if clean is not None:
            mid = _add_msg(s, cid, "patient", clean, now)
        doc = await s.get(m.Doctor, pat.doctor_id)
        if doc is not None and doc.is_active and doc.telegram_chat_id is not None:
            ref = str(pat.pseudo_id)[:8]
            url = f"{base_url.rstrip('/')}/consultations?consultation_id={cid}"
            rsn = t(f"alert_consultation_{source}")
            msg = OutboundMessage(
                text=t("doctor_alert_escalation", patient_ref=ref, reason=rsn, cabinet_url=url)
            )
            key = f"cons_open:{cid.hex}"
            oid = await audit.insert_outbox_in_tx(
                s, recipient_type="doctor", recipient_id=doc.id, message=msg, dedup_key=key, now=now
            )
            if oid is not None:
                oids.append(oid)
        _log(
            s,
            now,
            ("patient", None, pat.pseudo_id),
            "consultation_opened",
            {"consultation_id": str(cid), "source": source},
        )
        await uow.commit()

    await _dispatch(dispatcher, oids)
    if dispatcher is not None:
        coro = dispatcher.schedule_consultation_sla(cid, sla)
        await audit.safe_dispatch(coro, task_name="schedule_consultation_sla")
    return OpenConsultationResult(cid, mid, "queued", sla, tuple(oids))


async def add_patient_message(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    consultation_id: ids.ConsultationId,
    body: str | None = None,
    attachment: AttachmentInput | None = None,
    storage: AttachmentStorage | None = None,
) -> AddPatientMessageResult:
    """Добавляет сообщение или фото пациента и удаляет файл при откате БД."""
    clean = _clean_body(body)
    if clean is None and attachment is None:
        raise errors.ValidationError("Either message body or attachment must be provided.")
    if attachment is not None and storage is None:
        raise errors.ValidationError("Attachment storage is required when attachment is provided.")

    now, aid, stored = clock.now(), None, None
    async with uow_factory() as uow:
        s = uow.session
        cons = await _lock_cons(s, consultation_id, patient_id, by_doc=False, ev="cons_pat_denied")
        pat = _require_patient(await s.get(m.Patient, cons.patient_id), "cons_msg")
        if cons.status == "closed":
            logger.info("cons_msg_closed", consultation_id=str(consultation_id))
            raise errors.InvalidStateTransitionError("Consultation is closed.")
        try:
            if attachment is not None and storage is not None:
                ca, cm = m.ConsultationAttachment, m.ConsultationMessage
                c_q = (
                    select(func.count(ca.id))
                    .join(cm, ca.message_id == cm.id)
                    .where(cm.consultation_id == consultation_id)
                )
                if (await s.scalar(c_q) or 0) >= MAX_ATTACHMENTS_PER_CONSULTATION:
                    logger.warning("cons_att_limit", consultation_id=str(consultation_id))
                    det = {"max_attachments": MAX_ATTACHMENTS_PER_CONSULTATION}
                    raise errors.ValidationError(
                        "Attachment limit exceeded.", code="ATTACHMENT_LIMIT_EXCEEDED", details=det
                    )
                stored = await asyncio.to_thread(
                    storage.save, attachment.data, attachment.content_type
                )
            mid = _add_msg(s, consultation_id, "patient", clean or "[фото]", now)
            await uow.flush()
            if stored is not None:
                aid = ids.ConsultationAttachmentId(uuid4())
                st = stored
                s.add(
                    m.ConsultationAttachment(
                        id=aid,
                        message_id=mid,
                        storage_key=st.storage_key,
                        mime_type=st.mime_type,
                        size_bytes=st.size_bytes,
                        created_at=now,
                    )
                )
            if cons.status == "answered":
                cons.status = "in_progress"
            final_status = cons.status
            pl: dict[str, object] = {
                "consultation_id": str(consultation_id),
                "has_attachment": stored is not None,
            }
            _log(s, now, ("patient", None, pat.pseudo_id), "consultation_patient_message", pl)
            await uow.commit()
        except BaseException:
            if stored is not None and storage is not None:
                with contextlib.suppress(StorageError, AttachmentPathError):
                    await asyncio.to_thread(storage.delete, stored.storage_key)
                logger.error("cons_att_rollback_unlink", consultation_id=str(consultation_id))
            raise
    return AddPatientMessageResult(consultation_id, mid, aid, final_status)


async def add_doctor_reply(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    consultation_id: ids.ConsultationId,
    body: str,
    dispatcher: TaskDispatcher | None = None,
) -> AddDoctorReplyResult:
    clean, now = _clean_body(body), clock.now()
    if clean is None:
        raise errors.ValidationError("Message body must not be empty.")
    async with uow_factory() as uow:
        s = uow.session
        cons = await _lock_cons(s, consultation_id, doctor_id, by_doc=True, ev="cons_doc_denied")
        if cons.status == "closed":
            logger.info("cons_reply_closed", consultation_id=str(cons.id))
            raise errors.InvalidStateTransitionError("Consultation is closed.")
        mid = _add_msg(s, cons.id, "doctor", clean, now)
        if cons.first_response_at is None:
            cons.first_response_at = now
        cons.status, first_at = "answered", cons.first_response_at
        r_txt, key = t("consultation_doctor_reply", body=clean), f"cons_reply:{mid.hex}"
        spec = (r_txt, key, "consultation_doctor_replied", "reply_consultation")
        pl: dict[str, object] = {"consultation_id": str(cons.id), "message_id": str(mid)}
        oids = await _finish_doc(s, cons, doctor_id, now, spec, pl)
        await uow.commit()
    await _dispatch(dispatcher, oids)
    return AddDoctorReplyResult(consultation_id, mid, "answered", first_at, tuple(oids))


async def close_consultation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    consultation_id: ids.ConsultationId,
    outcome: ConsultationOutcome,
    closing_note: str | None = None,
    dispatcher: TaskDispatcher | None = None,
) -> CloseConsultationResult:
    """Закрывает консультацию врачом, фиксирует исход и поддерживает идемпотентный повтор."""
    if outcome not in OUTCOME_LABELS_RU:
        raise errors.ValidationError(f"Unsupported consultation outcome: {outcome!r}.")
    clean_note, now = _clean_body(closing_note), clock.now()
    async with uow_factory() as uow:
        s = uow.session
        cons = await _lock_cons(s, consultation_id, doctor_id, by_doc=True, ev="cons_close_denied")
        cid = ids.ConsultationId(cons.id)
        if cons.status == "closed":
            if cons.outcome == outcome:
                return CloseConsultationResult(
                    cid, "closed", outcome, cons.closed_at or now, False, ()
                )
            logger.info("cons_close_conflict", consultation_id=str(cons.id))
            raise errors.InvalidStateTransitionError("Consultation already closed.")
        if cons.first_response_at is None:
            cons.first_response_at = now
        cons.status, cons.outcome, cons.closed_at = "closed", outcome, now
        if clean_note is not None:
            _add_msg(s, cons.id, "doctor", clean_note, now)
        txt = t("consultation_closed", outcome_label=OUTCOME_LABELS_RU[outcome])
        if clean_note is not None:
            txt = f"{txt}\n\nКомментарий врача:\n{clean_note}"
        spec = (txt, f"cons_close:{cons.id.hex}", "consultation_closed", "close_consultation")
        pl: dict[str, object] = {"consultation_id": str(cons.id), "outcome": outcome}
        oids = await _finish_doc(s, cons, doctor_id, now, spec, pl)
        await uow.commit()
    await _dispatch(dispatcher, oids)
    return CloseConsultationResult(cid, "closed", outcome, now, True, tuple(oids))


async def open_doctor_consultation(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    patient_id: ids.PatientId,
    body: str | None = None,
    escalation_id: ids.EscalationId | None = None,
    dispatcher: TaskDispatcher | None = None,
) -> OpenConsultationResult:
    clean = _clean_body(body) if body is not None else None
    if body is not None and clean is None:
        raise errors.ValidationError("Message body must not be empty.")
    now, cid = clock.now(), ids.ConsultationId(uuid4())
    mid: ids.ConsultationMessageId | None = None
    oids: list[ids.OutboxId] = []
    status = "answered" if clean is not None else "in_progress"
    first_at = now if clean is not None else None

    async with uow_factory() as uow:
        s = uow.session
        pat_q = (
            select(m.Patient)
            .where(m.Patient.id == patient_id, m.Patient.doctor_id == doctor_id)
            .with_for_update()
        )
        pat = _require_patient(await s.scalar(pat_q), "cons_doc_open")

        triage_session_id: ids.TriageSessionId | None = None
        if escalation_id is not None:
            esc = await s.scalar(
                select(m.Escalation).where(
                    m.Escalation.id == escalation_id,
                    m.Escalation.doctor_id == doctor_id,
                    m.Escalation.patient_id == pat.id,
                )
            )
            if esc is None:
                raise errors.NotFoundError("Escalation not found.")
            raw_ts = esc.context.get("triage_session_id") if isinstance(esc.context, dict) else None
            if isinstance(raw_ts, str):
                with contextlib.suppress(ValueError):
                    ts_uuid = UUID(raw_ts)
                    ts = await s.get(m.TriageSession, ts_uuid)
                    if ts is not None and ts.patient_id == pat.id:
                        triage_session_id = ids.TriageSessionId(ts.id)

        s.add(
            m.Consultation(
                id=cid,
                patient_id=pat.id,
                doctor_id=pat.doctor_id,
                status=status,
                source="button",
                triage_session_id=triage_session_id,
                first_response_at=first_at,
                sla_deadline_at=None,
                created_at=now,
            )
        )
        await uow.flush()

        if clean is not None:
            mid = _add_msg(s, cid, "doctor", clean, now)
            if pat.status not in ("withdrawn", "unreachable") and pat.telegram_user_id is not None:
                msg = OutboundMessage(text=t("consultation_doctor_reply", body=clean))
                oid = await audit.insert_outbox_in_tx(
                    s,
                    recipient_type="patient",
                    recipient_id=pat.id,
                    message=msg,
                    dedup_key=f"cons_reply:{mid.hex}",
                    now=now,
                )
                if oid is not None:
                    oids.append(oid)

        audit.append_doctor_audit(
            s,
            now=now,
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="open_consultation",
            entity="consultation",
            entity_id=cid,
        )
        _log(
            s,
            now,
            ("doctor", doctor_id, pat.pseudo_id),
            "consultation_opened_by_doctor",
            {
                "consultation_id": str(cid),
                "has_initial_message": clean is not None,
                "escalation_id": str(escalation_id) if escalation_id is not None else None,
            },
        )
        await uow.commit()

    await _dispatch(dispatcher, oids)
    return OpenConsultationResult(cid, mid, status, None, tuple(oids))
