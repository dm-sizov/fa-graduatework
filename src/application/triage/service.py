from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Literal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import append_event_log, insert_outbox_in_tx
from application.escalations.service import create_escalation_in_tx
from application.ports import OutboundMessage, TaskDispatcher
from application.triage._free_text import handle_free_text
from application.triage._helpers import (
    DEFAULT_CONSULTATION_SLA_HOURS,
    FreeTextOutcome,
    FreeTextResult,
    MetricTriageResult,
    TriageRoutingResult,
    dispatch_routing,
    json_safe_inputs,
    load_active_plan_version,
    load_plan_definitions_in_tx,
    render_triage_text,
    validate_checkin_answers,
)
from application.uow import UnitOfWorkFactory
from domain.errors import ConsentRequiredError, NotFoundError, ValidationError
from domain.escalation import EscalationReason
from domain.ids import (
    CheckinDefId,
    ConsultationId,
    EscalationId,
    MetricEntryId,
    OutboxId,
    PatientId,
    PatientPseudoId,
    TriageSessionId,
)
from domain.protocol.schema import (
    ConditionSource,
    TriageLevel,
    TriageRuleSpec,
    triage_level_rank,
)
from domain.triage import TriageInputs, TriageResult, ValueBound, evaluate_triage
from i18n import t
from infrastructure.clock import Clock
from infrastructure.db.models import (
    CheckinDef,
    CheckinResponse,
    Consultation,
    Doctor,
    MetricDef,
    MetricEntry,
    Patient,
    PlanVersion,
    TriageSession,
)


async def _evaluate_and_persist_in_tx(
    session: AsyncSession,
    *,
    patient: Patient,
    plan_version: PlanVersion | None,
    trigger: Literal["checkin", "button", "metric"],
    checkin_def_id: CheckinDefId | None,
    answers: Mapping[str, object] | None,
    metrics: Mapping[str, object] | None,
    adherence: Mapping[str, object] | None,
    flags: Mapping[str, object] | None,
    now: datetime,
    base_url: str,
) -> tuple[TriageRoutingResult, list[OutboxId], tuple[ConsultationId, datetime] | None]:
    raw_answers = dict(answers) if answers is not None else {}
    raw_metrics = dict(metrics) if metrics is not None else {}
    raw_adherence = dict(adherence) if adherence is not None else {}
    raw_flags = dict(flags) if flags is not None else {}

    # Проверяем принадлежность опроса текущей версии плана строго до записи CheckinResponse
    cdef: CheckinDef | None = None
    if checkin_def_id is not None:
        if plan_version is None:
            raise NotFoundError("Active plan version not found for check-in.")
        cdef = await session.get(CheckinDef, checkin_def_id)
        if cdef is None or cdef.plan_version_id != plan_version.id:
            raise NotFoundError("Check-in definition not found in active plan version.")

    rule_specs: list[TriageRuleSpec] = []
    default_level = TriageLevel.OK
    engine_answers: dict[str, object] = dict(raw_answers)
    required_keys: set[tuple[ConditionSource, str]] = set()
    value_bounds: dict[tuple[ConditionSource, str], ValueBound] = {}
    had_parse_error = False

    if plan_version is not None:
        (
            rule_specs,
            default_level,
            engine_answers,
            required_keys,
            value_bounds,
            had_parse_error,
        ) = await load_plan_definitions_in_tx(
            session,
            patient=patient,
            plan_version=plan_version,
            cdef=cdef,
            raw_answers=raw_answers,
        )

    if checkin_def_id is not None and raw_answers:
        session.add(
            CheckinResponse(
                id=uuid4(),
                patient_id=patient.id,
                checkin_def_id=checkin_def_id,
                answers=json_safe_inputs(raw_answers),
                submitted_at=now,
            )
        )

    result = evaluate_triage(
        rule_specs,
        TriageInputs(
            answers=engine_answers,
            metrics=raw_metrics,
            adherence=raw_adherence,
            flags=raw_flags,
        ),
        required_keys=required_keys,
        value_bounds=value_bounds,
        default_level=default_level,
    )
    if had_parse_error and triage_level_rank(result.level) < triage_level_rank(
        TriageLevel.CONTACT_DOCTOR
    ):
        result = TriageResult(
            level=TriageLevel.CONTACT_DOCTOR,
            matched_rule_codes=result.matched_rule_codes,
            reason="engine_error",
            message_key="contact_default",
            is_fail_safe=True,
        )

    ts_id = TriageSessionId(uuid4())
    persisted_inputs: dict[str, object] = {
        "answers": json_safe_inputs(raw_answers),
        "metrics": json_safe_inputs(raw_metrics),
        "adherence": json_safe_inputs(raw_adherence),
        "flags": json_safe_inputs(raw_flags),
    }
    session.add(
        TriageSession(
            id=ts_id,
            patient_id=patient.id,
            plan_version_id=plan_version.id if plan_version is not None else None,
            trigger=trigger,
            inputs=persisted_inputs,
            level=result.level.value,
            rule_ids=list(result.matched_rule_codes),
            reason=result.reason,
            message_key=result.message_key,
            created_at=now,
        )
    )
    await session.flush()

    append_event_log(
        session,
        now=now,
        actor_type="patient",
        patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
        event_type="triage_evaluated",
        payload={
            "triage_session_id": str(ts_id),
            "trigger": trigger,
            "level": result.level.value,
            "reason": result.reason,
            "rule_ids": list(result.matched_rule_codes),
            "is_fail_safe": result.is_fail_safe,
        },
    )

    outbox_ids: list[OutboxId] = []
    escalation_id: EscalationId | None = None
    consultation_id: ConsultationId | None = None
    sla_schedule: tuple[ConsultationId, datetime] | None = None

    if result.level is TriageLevel.URGENT:
        esc_res = await create_escalation_in_tx(
            session,
            patient=patient,
            reason=EscalationReason.RED_FLAG,
            level=TriageLevel.URGENT,
            context={
                "triage_session_id": str(ts_id),
                "rule_ids": list(result.matched_rule_codes),
                "trigger": trigger,
            },
            dedup_key=f"red_flag:{ts_id.hex}",
            now=now,
            base_url=base_url,
        )
        escalation_id = esc_res.escalation_id
        if esc_res.outbox_id is not None:
            outbox_ids.append(esc_res.outbox_id)
    elif result.level is TriageLevel.CONTACT_DOCTOR:
        cons_id = ConsultationId(uuid4())
        sla_deadline = now + timedelta(hours=DEFAULT_CONSULTATION_SLA_HOURS)
        session.add(
            Consultation(
                id=cons_id,
                patient_id=patient.id,
                doctor_id=patient.doctor_id,
                status="queued",
                source="triage",
                triage_session_id=ts_id,
                sla_deadline_at=sla_deadline,
                created_at=now,
            )
        )
        await session.flush()
        doc = await session.get(Doctor, patient.doctor_id)
        if doc is not None and doc.is_active and doc.telegram_chat_id is not None:
            ref = str(patient.pseudo_id)[:8]
            url = f"{base_url.rstrip('/')}/consultations?consultation_id={cons_id}"
            rsn = t("alert_consultation_triage")
            msg = OutboundMessage(
                text=t("doctor_alert_escalation", patient_ref=ref, reason=rsn, cabinet_url=url)
            )
            oid = await insert_outbox_in_tx(
                session,
                recipient_type="doctor",
                recipient_id=doc.id,
                message=msg,
                dedup_key=f"cons_open:{cons_id.hex}",
                now=now,
            )
            if oid is not None:
                outbox_ids.append(oid)
        append_event_log(
            session,
            now=now,
            actor_type="patient",
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="consultation_opened",
            payload={"consultation_id": str(cons_id), "source": "triage"},
        )
        consultation_id = cons_id
        sla_schedule = (cons_id, sla_deadline)

    routing = TriageRoutingResult(
        triage_session_id=ts_id,
        level=result.level,
        reason=result.reason,
        message_key=result.message_key,
        patient_text=render_triage_text(result),
        matched_rule_codes=result.matched_rule_codes,
        is_fail_safe=result.is_fail_safe,
        escalation_id=escalation_id,
        consultation_id=consultation_id,
        outbox_ids=tuple(outbox_ids),
    )
    return (routing, outbox_ids, sla_schedule)


async def run_triage_and_route(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    trigger: Literal["checkin", "button", "metric"],
    checkin_def_id: CheckinDefId | None = None,
    answers: Mapping[str, object] | None = None,
    metrics: Mapping[str, object] | None = None,
    adherence: Mapping[str, object] | None = None,
    flags: Mapping[str, object] | None = None,
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> TriageRoutingResult:
    """Выполняет детерминированный триаж, сохраняет сессию и маршрутизирует результат."""
    now = clock.now()
    async with uow_factory() as uow:
        patient = await uow.session.get(Patient, patient_id)
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.status == "withdrawn":
            raise ConsentRequiredError("Consent withdrawn.")
        plan_version = await load_active_plan_version(uow.session, patient_id)
        routing, outbox_ids, sla_schedule = await _evaluate_and_persist_in_tx(
            uow.session,
            patient=patient,
            plan_version=plan_version,
            trigger=trigger,
            checkin_def_id=checkin_def_id,
            answers=answers,
            metrics=metrics,
            adherence=adherence,
            flags=flags,
            now=now,
            base_url=base_url,
        )
        await uow.commit()

    await dispatch_routing(dispatcher, outbox_ids, sla_schedule)
    return routing


async def record_metric_and_triage(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    metric_key: str,
    value: float,
    source: Literal["telegram", "checkin", "simulator"] = "telegram",
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
) -> MetricTriageResult:
    """Сохраняет показатель здоровья и в той же транзакции прогоняет правила триажа."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError("Metric value must be a finite number.")
    num_value = float(value)
    if not math.isfinite(num_value):
        raise ValidationError("Metric value must be finite.")

    now = clock.now()
    entry_id = MetricEntryId(uuid4())
    async with uow_factory() as uow:
        patient = await uow.session.get(Patient, patient_id)
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.status == "withdrawn":
            raise ConsentRequiredError("Consent withdrawn.")
        plan_version = await load_active_plan_version(uow.session, patient_id)
        if plan_version is None:
            raise NotFoundError("Active plan version not found.")

        mdef = await uow.session.scalar(
            select(MetricDef).where(
                MetricDef.plan_version_id == plan_version.id,
                MetricDef.key == metric_key,
            )
        )
        if mdef is None:
            raise NotFoundError(f"Metric definition '{metric_key}' not found.")
        if not (mdef.min_value <= num_value <= mdef.max_value):
            raise ValidationError(
                "Metric value is out of allowed bounds.",
                details={
                    "min_value": mdef.min_value,
                    "max_value": mdef.max_value,
                    "unit": mdef.unit,
                },
            )

        uow.session.add(
            MetricEntry(
                id=entry_id,
                patient_id=patient.id,
                metric_def_id=mdef.id,
                metric_key=metric_key,
                value=num_value,
                measured_at=now,
                source=source,
            )
        )
        routing, outbox_ids, sla_schedule = await _evaluate_and_persist_in_tx(
            uow.session,
            patient=patient,
            plan_version=plan_version,
            trigger="metric",
            checkin_def_id=None,
            answers=None,
            metrics={metric_key: num_value},
            adherence=None,
            flags=None,
            now=now,
            base_url=base_url,
        )
        await uow.commit()

    await dispatch_routing(dispatcher, outbox_ids, sla_schedule)
    return MetricTriageResult(
        metric_entry_id=entry_id,
        metric_key=metric_key,
        value=num_value,
        triage=routing,
    )


__all__ = [
    "DEFAULT_CONSULTATION_SLA_HOURS",
    "FreeTextOutcome",
    "FreeTextResult",
    "MetricTriageResult",
    "TriageRoutingResult",
    "handle_free_text",
    "record_metric_and_triage",
    "run_triage_and_route",
    "validate_checkin_answers",
]
