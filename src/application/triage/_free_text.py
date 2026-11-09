from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

from application.audit import append_event_log, insert_outbox_in_tx
from application.escalations.service import create_escalation_in_tx
from application.ports import OutboundMessage, TaskDispatcher
from application.triage._helpers import (
    DEFAULT_CONSULTATION_SLA_HOURS,
    FreeTextResult,
    dispatch_routing,
    load_active_plan_version,
)
from application.uow import UnitOfWorkFactory
from domain.errors import ConsentRequiredError, NotFoundError
from domain.escalation import EscalationReason
from domain.ids import (
    ConsultationId,
    OutboxId,
    PatientId,
    PatientPseudoId,
    TriageSessionId,
)
from domain.protocol.schema import EducationalCardSpec, FaqItemSpec, TriageLevel
from domain.triage import detect_red_flags, detect_stop_topic, match_faq
from i18n import t
from infrastructure.clock import Clock
from infrastructure.db.models import (
    Consultation,
    ConsultationMessage,
    Doctor,
    Patient,
    TriageSession,
)


async def handle_free_text(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    text: str,
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> FreeTextResult:
    """Обрабатывает свободный текст пациента: red flags -> стоп-темы -> FAQ -> fallback."""
    now = clock.now()
    outbox_ids: list[OutboxId] = []
    sla_schedule: tuple[ConsultationId, datetime] | None = None

    async with uow_factory() as uow:
        patient = await uow.session.get(Patient, patient_id)
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.status == "withdrawn":
            raise ConsentRequiredError("Consent withdrawn.")
        plan_version = await load_active_plan_version(uow.session, patient_id)
        pseudo_id = PatientPseudoId(patient.pseudo_id)

        rf = detect_red_flags(
            text,
            protocol_keywords=plan_version.red_flag_keywords if plan_version is not None else (),
        )
        if rf.matched:
            msg_key = rf.message_key or "urgent_default"
            ts_id = TriageSessionId(uuid4())
            uow.session.add(
                TriageSession(
                    id=ts_id,
                    patient_id=patient.id,
                    plan_version_id=plan_version.id if plan_version is not None else None,
                    trigger="free_text",
                    inputs={"matched_phrases": list(rf.matched_phrases), "source": rf.source},
                    level=TriageLevel.URGENT.value,
                    rule_ids=["free_text_red_flag"],
                    reason="red_flag",
                    message_key=msg_key,
                    created_at=now,
                )
            )
            await uow.flush()
            esc_res = await create_escalation_in_tx(
                uow.session,
                patient=patient,
                reason=EscalationReason.RED_FLAG,
                level=TriageLevel.URGENT,
                context={
                    "triage_session_id": str(ts_id),
                    "source": rf.source or "system",
                    "trigger": "free_text",
                },
                dedup_key=f"red_flag:{ts_id.hex}",
                now=now,
                base_url=base_url,
            )
            if esc_res.outbox_id is not None:
                outbox_ids.append(esc_res.outbox_id)
            append_event_log(
                uow.session,
                now=now,
                actor_type="patient",
                patient_pseudo_id=pseudo_id,
                event_type="free_text_red_flag",
                payload={
                    "triage_session_id": str(ts_id),
                    "message_key": msg_key,
                    "source": rf.source,
                },
            )
            await uow.commit()
            result = FreeTextResult(
                outcome="red_flag",
                response_text=t(msg_key),
                triage_session_id=ts_id,
                escalation_id=esc_res.escalation_id,
                outbox_ids=tuple(outbox_ids),
            )
        else:
            stop = detect_stop_topic(text)
            if stop.matched:
                cons_id = ConsultationId(uuid4())
                sla_deadline = now + timedelta(hours=DEFAULT_CONSULTATION_SLA_HOURS)
                uow.session.add(
                    Consultation(
                        id=cons_id,
                        patient_id=patient.id,
                        doctor_id=patient.doctor_id,
                        status="queued",
                        source="dose_question",
                        sla_deadline_at=sla_deadline,
                        created_at=now,
                    )
                )
                await uow.flush()
                uow.session.add(
                    ConsultationMessage(
                        id=uuid4(),
                        consultation_id=cons_id,
                        author="patient",
                        body=text,
                        created_at=now,
                    )
                )
                doctor = await uow.session.get(Doctor, patient.doctor_id)
                if doctor is not None and doctor.is_active and doctor.telegram_chat_id is not None:
                    alert_msg = OutboundMessage(
                        text=t(
                            "doctor_alert_escalation",
                            patient_ref=str(patient.pseudo_id)[:8],
                            reason=t("alert_consultation_dose_question"),
                            cabinet_url=f"{base_url.rstrip('/')}/consultations?consultation_id={cons_id}",
                        )
                    )
                    oid = await insert_outbox_in_tx(
                        uow.session,
                        recipient_type="doctor",
                        recipient_id=doctor.id,
                        message=alert_msg,
                        dedup_key=f"cons_open:{cons_id.hex}",
                        now=now,
                    )
                    if oid is not None:
                        outbox_ids.append(oid)
                append_event_log(
                    uow.session,
                    now=now,
                    actor_type="patient",
                    patient_pseudo_id=pseudo_id,
                    event_type="free_text_dose_refusal",
                    payload={"category": stop.category, "consultation_id": str(cons_id)},
                )
                await uow.commit()
                sla_schedule = (cons_id, sla_deadline)
                result = FreeTextResult(
                    outcome="dose_refusal",
                    response_text=t("dose_refusal"),
                    consultation_id=cons_id,
                    outbox_ids=tuple(outbox_ids),
                )
            else:
                faq_match = None
                if plan_version is not None:
                    faq_items = [FaqItemSpec.model_validate(item) for item in plan_version.faq_json]
                    cards = [
                        EducationalCardSpec.model_validate(card)
                        for card in plan_version.educational_cards_json
                    ]
                    faq_match = match_faq(text, faq_items=faq_items, educational_cards=cards)

                if (
                    faq_match is not None
                    and faq_match.matched
                    and faq_match.title is not None
                    and faq_match.body is not None
                ):
                    append_event_log(
                        uow.session,
                        now=now,
                        actor_type="patient",
                        patient_pseudo_id=pseudo_id,
                        event_type="free_text_faq_matched",
                        payload={
                            "kind": faq_match.kind,
                            "key": faq_match.key,
                            "score": round(faq_match.score, 4),
                        },
                    )
                    await uow.commit()
                    result = FreeTextResult(
                        outcome="faq_match",
                        response_text=f"{faq_match.title}\n\n{faq_match.body}",
                    )
                else:
                    append_event_log(
                        uow.session,
                        now=now,
                        actor_type="patient",
                        patient_pseudo_id=pseudo_id,
                        event_type="free_text_faq_fallback",
                    )
                    await uow.commit()
                    result = FreeTextResult(
                        outcome="fallback",
                        response_text=t("faq_fallback_prompt"),
                        suggest_consultation=True,
                    )

    await dispatch_routing(dispatcher, outbox_ids, sla_schedule)
    return result
