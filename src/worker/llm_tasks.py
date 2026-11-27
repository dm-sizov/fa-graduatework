from __future__ import annotations

import asyncio
from uuid import UUID

from taskiq import AcknowledgeType

from application.llm import LlmHelperService, mark_artifact_timed_out, process_llm_artifact
from application.ports.llm import LlmPort
from domain.ids import LlmArtifactId, PatientPseudoId
from infrastructure.llm import FakeLlmAdapter, create_llm_adapter
from infrastructure.logging import get_logger
from worker.broker import WorkerRuntime, broker, get_worker_runtime

logger = get_logger(__name__)

LLM_TASK_TIMEOUT_SECONDS: float = 15.0


def _resolve_llm_port(rt: WorkerRuntime) -> LlmPort:
    if rt.llm_port is None:
        rt.llm_port = (
            create_llm_adapter(rt.settings, rt.clock)
            if rt.settings.llm_enabled
            else FakeLlmAdapter()
        )
    return rt.llm_port


def _build_llm_service(rt: WorkerRuntime) -> LlmHelperService:
    return LlmHelperService(rt.uow_factory, rt.clock, _resolve_llm_port(rt), rt.settings)


def _task_timeouts(rt: WorkerRuntime) -> tuple[float, float]:
    base = min(rt.settings.llm_timeout_seconds, LLM_TASK_TIMEOUT_SECONDS)
    inner = max(0.01, base * 0.7)
    outer = min(max(base, inner + 0.5), LLM_TASK_TIMEOUT_SECONDS)
    return outer, inner


@broker.task(
    task_name="worker.llm_tasks:generate_llm_artifact",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
)
async def generate_llm_artifact(artifact_id: str) -> str:
    """Обрабатывает pending LLM-артефакт (L3/L4) в пределах жёсткого таймаута."""
    rt = get_worker_runtime()
    outer_timeout, inner_timeout = _task_timeouts(rt)
    art_id = LlmArtifactId(UUID(artifact_id))
    coro = process_llm_artifact(
        rt.uow_factory,
        rt.clock,
        artifact_id=art_id,
        llm_port=_resolve_llm_port(rt),
        settings=rt.settings,
        llm_timeout_seconds=inner_timeout,
    )
    try:
        return (await asyncio.wait_for(coro, timeout=outer_timeout)).status
    except TimeoutError:
        logger.warning("llm_artifact_task_timeout", artifact_id=artifact_id)
        await mark_artifact_timed_out(
            rt.uow_factory, rt.clock, artifact_id=art_id, provider=rt.settings.llm_provider
        )
        return "failed"


@broker.task(
    task_name="worker.llm_tasks:rephrase_faq_l2",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
)
async def rephrase_faq_l2(
    faq_text: str,
    allowed_numbers: list[str | int | float],
    allowed_drug_names: list[str],
    doctor_llm_enabled: bool,
    patient_pseudo_id: str | None = None,
) -> str:
    """Переформулирует ответ FAQ и при ошибке возвращает исходный текст."""
    rt = get_worker_runtime()
    outer_timeout, inner_timeout = _task_timeouts(rt)
    pseudo = PatientPseudoId(UUID(patient_pseudo_id)) if patient_pseudo_id else None
    coro = _build_llm_service(rt).rephrase_faq(
        faq_text=faq_text,
        allowed_numbers=allowed_numbers,
        allowed_drug_names=allowed_drug_names,
        doctor_llm_enabled=doctor_llm_enabled,
        patient_pseudo_id=pseudo,
        llm_timeout_seconds=inner_timeout,
    )
    try:
        return (await asyncio.wait_for(coro, timeout=outer_timeout)).text
    except TimeoutError:
        logger.warning("llm_l2_task_timeout", timeout_seconds=outer_timeout)
        return faq_text


__all__ = [
    "LLM_TASK_TIMEOUT_SECONDS",
    "generate_llm_artifact",
    "rephrase_faq_l2",
]
