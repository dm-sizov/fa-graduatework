from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from api.deps import get_clock, get_current_doctor, get_dispatcher, get_uow, require_csrf
from api.schemas.clinical import (
    CloseConsultationRequest,
    CloseConsultationResponse,
    ConsultationDetailResponse,
    ConsultationListResponse,
    ConsultationMessageResponse,
    ConsultationStatus,
    CreateConsultationMessageRequest,
    CreateConsultationMessageResponse,
)
from application.auth import AuthenticatedSession
from application.consultations import (
    close_and_load_consultation,
    get_consultation_detail,
    list_consultations,
    reply_and_load_message,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.ids import ConsultationId, PatientId
from infrastructure.clock import Clock

router = APIRouter(prefix="/consultations", tags=["consultations"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
ClockDep = Annotated[Clock, Depends(get_clock)]
DispatcherDep = Annotated[TaskDispatcher, Depends(get_dispatcher)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]
CsrfSessionDep = Annotated[AuthenticatedSession, Depends(require_csrf)]


@router.get("", response_model=ConsultationListResponse)
async def get_consultations(
    session: SessionDep,
    uow_factory: UowDep,
    status: ConsultationStatus | Literal["open"] | None = None,
    patient_id: UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ConsultationListResponse:
    """Возвращает страницу обращений пациентов в очереди врача."""
    page = await list_consultations(
        uow_factory,
        doctor_id=session.doctor.id,
        patient_id=PatientId(patient_id) if patient_id is not None else None,
        status=status,
        cursor=cursor,
        limit=limit,
    )
    return ConsultationListResponse.model_validate(page)


@router.get("/{id}", response_model=ConsultationDetailResponse)
async def get_consultation(
    id: UUID,
    session: SessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    poll: bool = False,
) -> ConsultationDetailResponse:
    """Возвращает детали консультации, сообщения и последний черновик."""
    rec = await get_consultation_detail(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        consultation_id=ConsultationId(id),
        poll=poll,
    )
    return ConsultationDetailResponse.model_validate(rec)


@router.post("/{id}/messages", status_code=201, response_model=CreateConsultationMessageResponse)
async def post_consultation_message(
    id: UUID,
    body: CreateConsultationMessageRequest,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    dispatcher: DispatcherDep,
) -> CreateConsultationMessageResponse:
    """Отправляет ответ врача пациенту в открытой консультации."""
    msg = await reply_and_load_message(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        consultation_id=ConsultationId(id),
        body=body.body,
        dispatcher=dispatcher,
    )
    return CreateConsultationMessageResponse(
        message=ConsultationMessageResponse.model_validate(msg)
    )


@router.post("/{id}/close", response_model=CloseConsultationResponse)
async def post_consultation_close(
    id: UUID,
    body: CloseConsultationRequest,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    dispatcher: DispatcherDep,
) -> CloseConsultationResponse:
    """Закрывает консультацию с указанием исхода и необязательной заметки."""
    cons = await close_and_load_consultation(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        consultation_id=ConsultationId(id),
        outcome=body.outcome,
        closing_note=body.closing_note,
        dispatcher=dispatcher,
    )
    return CloseConsultationResponse.model_validate({"consultation": cons})


__all__ = ["router"]
