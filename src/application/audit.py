from __future__ import annotations

from collections.abc import Awaitable, Mapping
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from application.ports.channel import OutboundMessage, to_outbox_payload
from domain.ids import DoctorAuditId, DoctorId, EventLogId, OutboxId, PatientPseudoId
from infrastructure.db.models import DoctorAudit, EventLog, Outbox
from infrastructure.logging import get_correlation_id, get_logger

logger = get_logger(__name__)


def append_event_log(
    session: AsyncSession,
    *,
    now: datetime,
    actor_type: str,
    event_type: str,
    actor_id: UUID | None = None,
    patient_pseudo_id: PatientPseudoId | None = None,
    payload: Mapping[str, object] | None = None,
) -> EventLogId:
    """Добавляет append-only запись в event_log в текущей транзакции."""
    event_id = EventLogId(uuid4())
    session.add(
        EventLog(
            id=event_id,
            at=now,
            actor_type=actor_type,
            actor_id=actor_id,
            patient_pseudo_id=patient_pseudo_id,
            type=event_type,
            correlation_id=get_correlation_id(),
            payload=dict(payload) if payload is not None else {},
        )
    )
    return event_id


def append_doctor_audit(
    session: AsyncSession,
    *,
    now: datetime,
    doctor_id: DoctorId | None,
    actor_kind: Literal["doctor", "admin_cli"],
    action: str,
    entity: str,
    entity_id: UUID | None = None,
) -> DoctorAuditId:
    audit_id = DoctorAuditId(uuid4())
    session.add(
        DoctorAudit(
            id=audit_id,
            doctor_id=doctor_id,
            actor_kind=actor_kind,
            action=action,
            entity=entity,
            entity_id=entity_id,
            at=now,
        )
    )
    return audit_id


async def insert_outbox_in_tx(
    session: AsyncSession,
    *,
    recipient_type: Literal["patient", "doctor"],
    recipient_id: UUID,
    message: OutboundMessage,
    dedup_key: str,
    now: datetime,
    max_attempts: int = 5,
) -> OutboxId | None:
    """Идемпотентно вставляет запись в outbox до коммита транзакции."""
    stmt = (
        postgresql.insert(Outbox)
        .values(
            id=uuid4(),
            recipient_type=recipient_type,
            recipient_id=recipient_id,
            channel="telegram",
            payload=to_outbox_payload(message),
            status="pending",
            attempts=0,
            max_attempts=max_attempts,
            next_attempt_at=now,
            dedup_key=dedup_key,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=["dedup_key"])
        .returning(Outbox.id)
    )
    row_id = await session.scalar(stmt)
    return OutboxId(row_id) if row_id is not None else None


async def safe_dispatch(coro: Awaitable[None], *, task_name: str) -> None:
    """Ставит задачу после коммита, не роняя транзакцию при недоступности Redis."""
    try:
        await coro
    except Exception as exc:
        logger.warning(
            "task_dispatch_failed",
            task_name=task_name,
            error_type=type(exc).__name__,
        )


__all__ = [
    "append_doctor_audit",
    "append_event_log",
    "insert_outbox_in_tx",
    "safe_dispatch",
]
