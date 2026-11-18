from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from api.deps import get_clock, get_current_doctor, get_dispatcher, get_uow, require_csrf
from api.schemas.plans import (
    CreatePlanVersionRequest,
    CreatePlanVersionResponse,
    PlanCompleteResponse,
    PlanPauseRequest,
    PlanPauseResponse,
    PlanVersionDetail,
    PlanVersionListResponse,
)
from application.auth import AuthenticatedSession
from application.onboarding import toggle_pause
from application.plans import (
    CreatePlanVersionCommand,
    PlanVersionRecord,
    complete_plan,
    create_plan_version,
    list_plan_versions,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.ids import PatientId, ProtocolTemplateId
from infrastructure.clock import Clock

router = APIRouter(prefix="/patients", tags=["plans"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
ClockDep = Annotated[Clock, Depends(get_clock)]
DispatcherDep = Annotated[TaskDispatcher, Depends(get_dispatcher)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]
CsrfSessionDep = Annotated[AuthenticatedSession, Depends(require_csrf)]


def _to_version_detail(rec: PlanVersionRecord) -> PlanVersionDetail:
    return PlanVersionDetail.model_validate(rec)


@router.post("/{id}/plan/versions", status_code=201, response_model=CreatePlanVersionResponse)
async def post_plan_version(
    id: UUID,
    body: CreatePlanVersionRequest,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    dispatcher: DispatcherDep,
) -> CreatePlanVersionResponse:
    """Создаёт новую версию плана лечения пациента."""
    tpl_id = ProtocolTemplateId(body.template_id) if body.template_id is not None else None
    cmd = CreatePlanVersionCommand(
        doctor_id=session.doctor.id,
        patient_id=PatientId(id),
        spec=body.to_protocol_spec(),
        template_id=tpl_id,
        change_note=body.change_note,
    )
    res = await create_plan_version(uow_factory, clock, cmd, dispatcher=dispatcher)
    return CreatePlanVersionResponse.model_validate(res)


@router.get("/{id}/plan/versions", response_model=PlanVersionListResponse)
async def get_plan_versions(
    id: UUID, session: SessionDep, uow_factory: UowDep
) -> PlanVersionListResponse:
    """Возвращает историю версий плана пациента."""
    records = await list_plan_versions(
        uow_factory, doctor_id=session.doctor.id, patient_id=PatientId(id)
    )
    return PlanVersionListResponse(items=[_to_version_detail(r) for r in records])


@router.post("/{id}/plan/pause", response_model=PlanPauseResponse)
async def post_plan_pause(
    id: UUID,
    body: PlanPauseRequest,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    dispatcher: DispatcherDep,
) -> PlanPauseResponse:
    """Ставит план пациента на паузу либо возобновляет выполнение."""
    res = await toggle_pause(
        uow_factory,
        clock,
        patient_id=PatientId(id),
        paused=body.paused,
        actor_doctor_id=session.doctor.id,
        dispatcher=dispatcher,
    )
    return PlanPauseResponse(status="paused" if res.status == "paused" else "active")


@router.post("/{id}/plan/complete", response_model=PlanCompleteResponse)
async def post_plan_complete(
    id: UUID,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    dispatcher: DispatcherDep,
) -> PlanCompleteResponse:
    """Завершает активный план пациента и отменяет будущие напоминания."""
    res = await complete_plan(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        patient_id=PatientId(id),
        dispatcher=dispatcher,
    )
    return PlanCompleteResponse.model_validate(res)


__all__ = ["router"]
