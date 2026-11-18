from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from api.deps import get_current_doctor, get_uow
from api.schemas.plans import (
    ProtocolTemplateDetail,
    ProtocolTemplateListResponse,
    ProtocolTemplateSummary,
)
from application.auth import AuthenticatedSession
from application.plans import get_protocol_template, list_protocol_templates
from application.uow import UnitOfWorkFactory
from domain.ids import ProtocolTemplateId

router = APIRouter(prefix="/protocols", tags=["protocols"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]


@router.get("", response_model=ProtocolTemplateListResponse)
async def get_protocols(
    session: SessionDep,
    uow_factory: UowDep,
) -> ProtocolTemplateListResponse:
    """Возвращает системные и врачебные шаблоны клинических протоколов."""
    rows = await list_protocol_templates(uow_factory, doctor_id=session.doctor.id)
    return ProtocolTemplateListResponse(
        items=[ProtocolTemplateSummary.model_validate(row) for row in rows]
    )


@router.get("/{id}", response_model=ProtocolTemplateDetail)
async def get_protocol_detail(
    id: UUID,
    session: SessionDep,
    uow_factory: UowDep,
) -> ProtocolTemplateDetail:
    """Возвращает полное содержимое шаблона протокола."""
    rec = await get_protocol_template(
        uow_factory,
        doctor_id=session.doctor.id,
        template_id=ProtocolTemplateId(id),
    )
    return ProtocolTemplateDetail.model_validate(rec)


__all__ = ["router"]
