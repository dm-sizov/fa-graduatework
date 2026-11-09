from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import safe_dispatch
from application.ports import TaskDispatcher
from domain.ids import (
    ConsultationId,
    EscalationId,
    MetricEntryId,
    OutboxId,
    PatientId,
    TriageSessionId,
)
from domain.protocol.schema import (
    ConditionSource,
    QuestionSpec,
    QuestionType,
    TriageLevel,
    TriageRuleSpec,
)
from domain.triage import DEFAULT_TRIAGE_MESSAGE_KEYS, TriageResult, ValueBound
from i18n import get_catalog, t
from infrastructure.db.models import CheckinDef, MetricDef, Patient, Plan, PlanVersion, TriageRule
from infrastructure.logging import get_logger

logger = get_logger(__name__)

DEFAULT_CONSULTATION_SLA_HOURS: int = 4

FreeTextOutcome = Literal["red_flag", "dose_refusal", "faq_match", "fallback"]


@dataclass(frozen=True, slots=True)
class TriageRoutingResult:
    triage_session_id: TriageSessionId
    level: TriageLevel
    reason: str
    message_key: str
    patient_text: str
    matched_rule_codes: tuple[str, ...]
    is_fail_safe: bool
    escalation_id: EscalationId | None = None
    consultation_id: ConsultationId | None = None
    outbox_ids: tuple[OutboxId, ...] = ()


@dataclass(frozen=True, slots=True)
class MetricTriageResult:
    metric_entry_id: MetricEntryId
    metric_key: str
    value: float
    triage: TriageRoutingResult


@dataclass(frozen=True, slots=True)
class FreeTextResult:
    outcome: FreeTextOutcome
    response_text: str
    triage_session_id: TriageSessionId | None = None
    escalation_id: EscalationId | None = None
    consultation_id: ConsultationId | None = None
    outbox_ids: tuple[OutboxId, ...] = ()
    suggest_consultation: bool = False


def validate_checkin_answers(
    questions: Sequence[QuestionSpec],
    raw_answers: Mapping[str, object],
) -> tuple[
    dict[str, object],
    set[tuple[ConditionSource, str]],
    dict[tuple[ConditionSource, str], ValueBound],
]:
    """Проверяет типы ответов опроса; невалидные значения помечаются NaN для fail-safe."""
    engine_answers: dict[str, object] = dict(raw_answers)
    required_keys: set[tuple[ConditionSource, str]] = set()
    value_bounds: dict[tuple[ConditionSource, str], ValueBound] = {}

    for question in questions:
        if question.required:
            required_keys.add((ConditionSource.ANSWER, question.id))
        if (
            question.type in (QuestionType.SCALE, QuestionType.NUMBER)
            and question.min is not None
            and question.max is not None
        ):
            value_bounds[(ConditionSource.ANSWER, question.id)] = ValueBound(
                question.min,
                question.max,
            )

        if question.id not in raw_answers or raw_answers[question.id] is None:
            continue
        val = raw_answers[question.id]
        if question.type is QuestionType.BOOL:
            if not isinstance(val, bool):
                engine_answers[question.id] = float("nan")
        elif question.type is QuestionType.CHOICE:
            allowed = {opt.value for opt in (question.options or ())}
            if not isinstance(val, str) or val not in allowed:
                engine_answers[question.id] = float("nan")
        elif question.type is QuestionType.SCALE:
            is_valid_scale = (isinstance(val, int) and not isinstance(val, bool)) or (
                isinstance(val, float) and math.isfinite(val) and val.is_integer()
            )
            if not is_valid_scale:
                engine_answers[question.id] = float("nan")
        elif question.type is QuestionType.TEXT and (not isinstance(val, str) or not val.strip()):
            engine_answers[question.id] = float("nan")

    return (engine_answers, required_keys, value_bounds)


def json_safe_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): json_safe_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe_value(item) for item in value]
    return None


def json_safe_inputs(raw: Mapping[str, object]) -> dict[str, object]:
    """Удаляет NaN/Inf и несериализуемые значения перед записью в JSONB."""
    return {str(k): json_safe_value(v) for k, v in raw.items()}


def render_triage_text(result: TriageResult) -> str:
    catalog = get_catalog()
    key = (
        result.message_key
        if catalog.has_key(result.message_key)
        else DEFAULT_TRIAGE_MESSAGE_KEYS[result.level]
    )
    return t(key)


async def load_active_plan_version(
    session: AsyncSession,
    patient_id: PatientId,
) -> PlanVersion | None:
    plan = await session.scalar(
        select(Plan).where(
            Plan.patient_id == patient_id,
            Plan.status.in_(("active", "paused")),
            Plan.current_version_id.is_not(None),
        )
    )
    if plan is None or plan.current_version_id is None:
        return None
    return await session.get(PlanVersion, plan.current_version_id)


async def dispatch_routing(
    dispatcher: TaskDispatcher | None,
    outbox_ids: Sequence[OutboxId],
    sla_schedule: tuple[ConsultationId, datetime] | None,
) -> None:
    if dispatcher is None:
        return
    for oid in outbox_ids:
        await safe_dispatch(dispatcher.enqueue_deliver_outbox(oid), task_name="deliver_outbox")
    if sla_schedule is not None:
        cons_id, deadline = sla_schedule
        await safe_dispatch(
            dispatcher.schedule_consultation_sla(cons_id, deadline),
            task_name="check_consultation_sla",
        )


async def load_plan_definitions_in_tx(
    session: AsyncSession,
    *,
    patient: Patient,
    plan_version: PlanVersion,
    cdef: CheckinDef | None,
    raw_answers: Mapping[str, object],
) -> tuple[
    list[TriageRuleSpec],
    TriageLevel,
    dict[str, object],
    set[tuple[ConditionSource, str]],
    dict[tuple[ConditionSource, str], ValueBound],
    bool,
]:
    """Загружает правила, метрики и вопросы поштучно: сбой одной записи не глушит красные флаги."""
    pseudo_str = str(patient.pseudo_id)
    had_parse_error = False
    rule_specs: list[TriageRuleSpec] = []
    required_keys: set[tuple[ConditionSource, str]] = set()
    value_bounds: dict[tuple[ConditionSource, str], ValueBound] = {}
    engine_answers: dict[str, object] = dict(raw_answers)

    try:
        default_level = TriageLevel(plan_version.triage_default_level)
    except Exception as exc:
        had_parse_error = True
        default_level = TriageLevel.OK
        logger.error(
            "triage_definition_load_failed",
            patient_pseudo_id=pseudo_str,
            error_type=type(exc).__name__,
        )

    db_rules = (
        await session.scalars(
            select(TriageRule).where(TriageRule.plan_version_id == plan_version.id)
        )
    ).all()
    for row in db_rules:
        try:
            rule_specs.append(
                TriageRuleSpec.model_validate(
                    {
                        "code": row.rule_code,
                        "priority": row.priority,
                        "is_red_flag": row.is_red_flag,
                        "level": row.level,
                        "message_key": row.message_key,
                        "when": row.condition,
                    }
                )
            )
        except Exception as exc:
            had_parse_error = True
            logger.error(
                "triage_definition_load_failed",
                patient_pseudo_id=pseudo_str,
                error_type=type(exc).__name__,
            )

    db_metrics = (
        await session.scalars(select(MetricDef).where(MetricDef.plan_version_id == plan_version.id))
    ).all()
    for mdef in db_metrics:
        try:
            value_bounds[(ConditionSource.METRIC, mdef.key)] = ValueBound(
                mdef.min_value,
                mdef.max_value,
            )
        except Exception as exc:
            had_parse_error = True
            logger.error(
                "triage_definition_load_failed",
                patient_pseudo_id=pseudo_str,
                error_type=type(exc).__name__,
            )

    if cdef is not None:
        parsed_questions: list[QuestionSpec] = []
        for raw_question in cdef.questions:
            try:
                parsed_questions.append(QuestionSpec.model_validate(raw_question))
            except Exception as exc:
                had_parse_error = True
                logger.error(
                    "triage_definition_load_failed",
                    patient_pseudo_id=pseudo_str,
                    error_type=type(exc).__name__,
                )
        engine_answers, req_keys, ans_bounds = validate_checkin_answers(
            parsed_questions, raw_answers
        )
        required_keys.update(req_keys)
        value_bounds.update(ans_bounds)

    return (
        rule_specs,
        default_level,
        engine_answers,
        required_keys,
        value_bounds,
        had_parse_error,
    )
