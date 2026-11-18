from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from api.deps import get_clock, get_current_doctor, get_uow, require_csrf
from api.schemas.clinical import (
    EscalationActionResponse,
    EscalationDetail,
    EscalationListResponse,
    EscalationReasonLiteral,
    EscalationStatusLiteral,
)
from application.auth import AuthenticatedSession
from application.escalations import (
    ack_and_load_escalation,
    close_and_load_escalation,
    list_escalations,
)
from application.uow import UnitOfWorkFactory
from domain.ids import EscalationId, PatientId
from infrastructure.clock import Clock

router = APIRouter(prefix="/escalations", tags=["escalations"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
ClockDep = Annotated[Clock, Depends(get_clock)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]
CsrfSessionDep = Annotated[AuthenticatedSession, Depends(require_csrf)]


@router.get("", response_model=EscalationListResponse)
async def get_escalations(
    session: SessionDep,
    uow_factory: UowDep,
    status: EscalationStatusLiteral | None = None,
    reason: EscalationReasonLiteral | None = None,
    patient_id: UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> EscalationListResponse:
    """Возвращает страницу эскалаций врача по статусу, причине и пациенту."""
    page = await list_escalations(
        uow_factory,
        doctor_id=session.doctor.id,
        status=status,
        reason=reason,
        patient_id=PatientId(patient_id) if patient_id is not None else None,
        cursor=cursor,
        limit=limit,
    )
    return EscalationListResponse.model_validate(page)


@router.post("/{id}/ack", response_model=EscalationActionResponse)
async def post_escalation_ack(
    id: UUID,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
) -> EscalationActionResponse:
    """Подтверждает взятие эскалации врачом в работу."""
    rec = await ack_and_load_escalation(
        uow_factory, clock, escalation_id=EscalationId(id), doctor_id=session.doctor.id
    )
    return EscalationActionResponse(escalation=EscalationDetail.model_validate(rec))


@router.post("/{id}/close", response_model=EscalationActionResponse)
async def post_escalation_close(
    id: UUID,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
) -> EscalationActionResponse:
    """Закрывает эскалацию после отработки врачом."""
    rec = await close_and_load_escalation(
        uow_factory, clock, escalation_id=EscalationId(id), doctor_id=session.doctor.id
    )
    return EscalationActionResponse(escalation=EscalationDetail.model_validate(rec))


__all__ = ["router"]
