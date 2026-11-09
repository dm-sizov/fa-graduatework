from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import append_doctor_audit, append_event_log, safe_dispatch
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain import errors, ids
from infrastructure.clock import Clock
from infrastructure.db import models as m

L3_DRAFT_PROMPT_VERSION: str = "l3_draft_v1"
L4_SUMMARY_PROMPT_VERSION: str = "l4_summary_v1"


@dataclass(frozen=True, slots=True)
class LlmArtifactQueuedResult:
    artifact_id: ids.LlmArtifactId
    status: Literal["pending"] = "pending"


@dataclass(frozen=True, slots=True)
class LlmArtifactRecord:
    id: ids.LlmArtifactId
    role: str
    status: str
    content: str | None
    prompt_version: str
    provider: str
    validator_passed: bool | None
    created_at: datetime


def _to_record(row: m.LlmArtifact) -> LlmArtifactRecord:
    return LlmArtifactRecord(
        id=ids.LlmArtifactId(row.id),
        role=row.role,
        status=row.status,
        content=row.content,
        prompt_version=row.prompt_version,
        provider=row.provider,
        validator_passed=row.validator_passed,
        created_at=row.created_at,
    )


async def _require_llm_enabled_doctor(
    session: AsyncSession,
    doctor_id: ids.DoctorId,
    *,
    global_llm_enabled: bool,
) -> None:
    if not global_llm_enabled:
        raise errors.FeatureDisabledError("LLM assistant is globally disabled.")
    doc_llm = await session.scalar(
        select(m.Doctor.llm_enabled).where(m.Doctor.id == doctor_id, m.Doctor.is_active.is_(True))
    )
    if doc_llm is None:
        raise errors.NotFoundError("Doctor not found.")
    if not doc_llm:
        raise errors.FeatureDisabledError("LLM assistant is disabled for this doctor.")


def _queue_artifact_in_tx(
    session: AsyncSession,
    *,
    now: datetime,
    artifact_id: ids.LlmArtifactId,
    doctor_id: ids.DoctorId,
    patient_id: UUID,
    pseudo_id: UUID,
    consultation_id: UUID | None,
    role: Literal["L3_draft", "L4_summary"],
    prompt_version: str,
    llm_provider: str,
    audit_action: str,
) -> None:
    session.add(
        m.LlmArtifact(
            id=artifact_id,
            patient_id=patient_id,
            doctor_id=doctor_id,
            consultation_id=consultation_id,
            role=role,
            status="pending",
            content=None,
            prompt_version=prompt_version,
            provider=llm_provider,
            validator_passed=None,
            gate_replacements=0,
            latency_ms=None,
            created_at=now,
            completed_at=None,
        )
    )
    append_doctor_audit(
        session,
        now=now,
        doctor_id=doctor_id,
        actor_kind="doctor",
        action=audit_action,
        entity="llm_artifact",
        entity_id=artifact_id,
    )
    append_event_log(
        session,
        now=now,
        actor_type="doctor",
        actor_id=doctor_id,
        patient_pseudo_id=ids.PatientPseudoId(pseudo_id),
        event_type="llm_artifact_queued",
        payload={"artifact_id": str(artifact_id), "role": role},
    )


async def request_consultation_draft(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    consultation_id: ids.ConsultationId,
    global_llm_enabled: bool,
    llm_provider: str,
    dispatcher: TaskDispatcher | None = None,
) -> LlmArtifactQueuedResult:
    """Ставит генерацию черновика ответа врача в очередь после проверки прав и согласия."""
    if not global_llm_enabled:
        raise errors.FeatureDisabledError("LLM assistant is globally disabled.")
    now, artifact_id = clock.now(), ids.LlmArtifactId(uuid4())
    async with uow_factory() as uow:
        await _require_llm_enabled_doctor(
            uow.session, doctor_id, global_llm_enabled=global_llm_enabled
        )
        c, p = m.Consultation, m.Patient
        row = (
            await uow.session.execute(
                select(c.id, c.status, p.id, p.pseudo_id, p.status, p.deleted_at)
                .join(p, c.patient_id == p.id)
                .where(c.id == consultation_id, c.doctor_id == doctor_id)
            )
        ).first()
        if row is None:
            raise errors.NotFoundError("Consultation not found.")
        cons_id, cons_status, pat_id, pseudo_id, pat_status, pat_deleted_at = row
        if pat_status in ("invited", "withdrawn") or pat_deleted_at is not None:
            raise errors.ConsentRequiredError("Patient consent is required.")
        if cons_status == "closed":
            raise errors.InvalidStateTransitionError(
                "Cannot generate draft for a closed consultation."
            )
        _queue_artifact_in_tx(
            uow.session,
            now=now,
            artifact_id=artifact_id,
            doctor_id=doctor_id,
            patient_id=pat_id,
            pseudo_id=pseudo_id,
            consultation_id=cons_id,
            role="L3_draft",
            prompt_version=L3_DRAFT_PROMPT_VERSION,
            llm_provider=llm_provider,
            audit_action="request_llm_draft",
        )
        await uow.commit()
    if dispatcher is not None:
        await safe_dispatch(
            dispatcher.enqueue_llm_artifact(artifact_id), task_name="generate_llm_artifact"
        )
    return LlmArtifactQueuedResult(artifact_id=artifact_id, status="pending")


async def request_patient_summary(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: ids.DoctorId,
    patient_id: ids.PatientId,
    global_llm_enabled: bool,
    llm_provider: str,
    dispatcher: TaskDispatcher | None = None,
) -> LlmArtifactQueuedResult:
    """Ставит генерацию сводки по пациенту в очередь после проверки прав и согласия."""
    if not global_llm_enabled:
        raise errors.FeatureDisabledError("LLM assistant is globally disabled.")
    now, artifact_id = clock.now(), ids.LlmArtifactId(uuid4())
    async with uow_factory() as uow:
        await _require_llm_enabled_doctor(
            uow.session, doctor_id, global_llm_enabled=global_llm_enabled
        )
        p = m.Patient
        row = (
            await uow.session.execute(
                select(p.id, p.pseudo_id, p.status, p.deleted_at).where(
                    p.id == patient_id, p.doctor_id == doctor_id
                )
            )
        ).first()
        if row is None:
            raise errors.NotFoundError("Patient not found.")
        pat_id, pseudo_id, pat_status, pat_deleted_at = row
        if pat_status in ("invited", "withdrawn") or pat_deleted_at is not None:
            raise errors.ConsentRequiredError("Patient consent is required.")
        _queue_artifact_in_tx(
            uow.session,
            now=now,
            artifact_id=artifact_id,
            doctor_id=doctor_id,
            patient_id=pat_id,
            pseudo_id=pseudo_id,
            consultation_id=None,
            role="L4_summary",
            prompt_version=L4_SUMMARY_PROMPT_VERSION,
            llm_provider=llm_provider,
            audit_action="request_llm_summary",
        )
        await uow.commit()
    if dispatcher is not None:
        await safe_dispatch(
            dispatcher.enqueue_llm_artifact(artifact_id), task_name="generate_llm_artifact"
        )
    return LlmArtifactQueuedResult(artifact_id=artifact_id, status="pending")


async def get_llm_artifact(
    uow_factory: UnitOfWorkFactory,
    *,
    doctor_id: ids.DoctorId,
    artifact_id: ids.LlmArtifactId,
) -> LlmArtifactRecord:
    """Возвращает состояние LLM-артефакта при проверке принадлежности врачу."""
    async with uow_factory() as uow:
        row = await uow.session.scalar(
            select(m.LlmArtifact).where(
                m.LlmArtifact.id == artifact_id, m.LlmArtifact.doctor_id == doctor_id
            )
        )
        if row is None:
            raise errors.NotFoundError("LLM artifact not found.")
        return _to_record(row)


__all__ = [
    "L3_DRAFT_PROMPT_VERSION",
    "L4_SUMMARY_PROMPT_VERSION",
    "LlmArtifactQueuedResult",
    "LlmArtifactRecord",
    "get_llm_artifact",
    "request_consultation_draft",
    "request_patient_summary",
]
