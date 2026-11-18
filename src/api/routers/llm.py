from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from api.deps import (
    get_clock,
    get_current_doctor,
    get_dispatcher,
    get_settings,
    get_uow,
    require_csrf,
)
from api.schemas.clinical import LlmArtifactQueuedResponse, LlmArtifactResponse
from application.auth import AuthenticatedSession
from application.llm import (
    get_llm_artifact,
    request_consultation_draft,
    request_patient_summary,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.ids import ConsultationId, LlmArtifactId, PatientId
from infrastructure.clock import Clock
from infrastructure.config import Settings

router = APIRouter(tags=["llm"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
ClockDep = Annotated[Clock, Depends(get_clock)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
DispatcherDep = Annotated[TaskDispatcher, Depends(get_dispatcher)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]
CsrfSessionDep = Annotated[AuthenticatedSession, Depends(require_csrf)]


@router.post(
    "/consultations/{id}/llm-draft",
    status_code=202,
    response_model=LlmArtifactQueuedResponse,
)
async def post_consultation_llm_draft(
    id: UUID,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    settings: SettingsDep,
    dispatcher: DispatcherDep,
) -> LlmArtifactQueuedResponse:
    """Ставит в очередь асинхронную генерацию черновика ответа врача."""
    res = await request_consultation_draft(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        consultation_id=ConsultationId(id),
        global_llm_enabled=settings.llm_enabled,
        llm_provider=settings.llm_provider,
        dispatcher=dispatcher,
    )
    return LlmArtifactQueuedResponse.model_validate(res)


@router.post(
    "/patients/{id}/llm-summary",
    status_code=202,
    response_model=LlmArtifactQueuedResponse,
)
async def post_patient_llm_summary(
    id: UUID,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    settings: SettingsDep,
    dispatcher: DispatcherDep,
) -> LlmArtifactQueuedResponse:
    """Ставит в очередь асинхронную генерацию сводки по пациенту перед приёмом."""
    res = await request_patient_summary(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        patient_id=PatientId(id),
        global_llm_enabled=settings.llm_enabled,
        llm_provider=settings.llm_provider,
        dispatcher=dispatcher,
    )
    return LlmArtifactQueuedResponse.model_validate(res)


@router.get("/llm-artifacts/{artifact_id}", response_model=LlmArtifactResponse)
async def get_llm_artifact_status(
    artifact_id: UUID,
    session: SessionDep,
    uow_factory: UowDep,
) -> LlmArtifactResponse:
    """Возвращает статус и результат LLM-артефакта."""
    rec = await get_llm_artifact(
        uow_factory,
        doctor_id=session.doctor.id,
        artifact_id=LlmArtifactId(artifact_id),
    )
    return LlmArtifactResponse.model_validate(rec)


__all__ = ["router"]
