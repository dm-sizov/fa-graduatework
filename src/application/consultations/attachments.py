from __future__ import annotations

import asyncio
from dataclasses import dataclass

from sqlalchemy import select

from application.audit import append_doctor_audit
from application.uow import UnitOfWorkFactory
from domain.errors import NotFoundError
from domain.ids import ConsultationAttachmentId, ConsultationId, DoctorId
from infrastructure.clock import Clock
from infrastructure.db.models import Consultation, ConsultationAttachment, ConsultationMessage
from infrastructure.logging import get_logger
from infrastructure.storage import AttachmentStorage

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DownloadedAttachment:
    data: bytes
    mime_type: str
    size_bytes: int


async def get_consultation_attachment(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    storage: AttachmentStorage,
    *,
    doctor_id: DoctorId,
    consultation_id: ConsultationId,
    attachment_id: ConsultationAttachmentId,
) -> DownloadedAttachment:
    """Проверяет владение вложением, фиксирует чтение в аудите и читает файл вне транзакции."""
    async with uow_factory() as uow:
        row = (
            await uow.session.execute(
                select(ConsultationAttachment.storage_key, ConsultationAttachment.mime_type)
                .join(
                    ConsultationMessage,
                    ConsultationAttachment.message_id == ConsultationMessage.id,
                )
                .join(Consultation, ConsultationMessage.consultation_id == Consultation.id)
                .where(
                    ConsultationAttachment.id == attachment_id,
                    Consultation.id == consultation_id,
                    Consultation.doctor_id == doctor_id,
                )
            )
        ).first()
        if row is None:
            logger.warning(
                "consultation_attachment_not_found",
                consultation_id=str(consultation_id),
                attachment_id=str(attachment_id),
            )
            raise NotFoundError("Attachment not found.")
        storage_key, mime_type = row[0], row[1]
        append_doctor_audit(
            uow.session,
            now=clock.now(),
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="download_attachment",
            entity="consultation_attachment",
            entity_id=attachment_id,
        )
        await uow.commit()

    data = await asyncio.to_thread(storage.read, storage_key)
    return DownloadedAttachment(data=data, mime_type=mime_type, size_bytes=len(data))


__all__ = ["DownloadedAttachment", "get_consultation_attachment"]
