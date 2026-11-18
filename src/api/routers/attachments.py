from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from api.deps import get_clock, get_current_doctor, get_storage, get_uow
from application.auth import AuthenticatedSession
from application.consultations import get_consultation_attachment
from application.uow import UnitOfWorkFactory
from domain.ids import ConsultationAttachmentId, ConsultationId
from infrastructure.clock import Clock
from infrastructure.storage import AttachmentStorage

router = APIRouter(prefix="/consultations", tags=["attachments"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
ClockDep = Annotated[Clock, Depends(get_clock)]
StorageDep = Annotated[AttachmentStorage, Depends(get_storage)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]

_ATTACHMENT_HEADERS: dict[str, str] = {
    "Content-Disposition": "inline",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
}


@router.get("/{id}/attachments/{att_id}", responses={200: {"content": {"image/*": {}}}})
async def download_attachment(
    id: UUID,
    att_id: UUID,
    session: SessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    storage: StorageDep,
) -> Response:
    """Выдаёт вложение консультации владельцу и добавляет защитные заголовки."""
    att = await get_consultation_attachment(
        uow_factory,
        clock,
        storage,
        doctor_id=session.doctor.id,
        consultation_id=ConsultationId(id),
        attachment_id=ConsultationAttachmentId(att_id),
    )
    return Response(content=att.data, media_type=att.mime_type, headers=_ATTACHMENT_HEADERS)


__all__ = ["router"]
