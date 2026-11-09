from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import select, update

from application.audit import append_event_log, safe_dispatch
from application.escalations.service import create_escalation_in_tx
from application.ports import (
    BotBlockedError,
    ChannelAdapter,
    ChannelError,
    OutboundMessage,
    RateLimitError,
    TaskDispatcher,
    TemporaryDeliveryError,
    outbound_message_from_payload,
)
from application.uow import UnitOfWorkFactory
from domain.errors import ValidationError
from domain.escalation import EscalationReason
from domain.ids import EscalationId, OutboxId, PatientPseudoId
from domain.protocol.schema import TriageLevel
from infrastructure.clock import Clock
from infrastructure.db.models import Doctor, Outbox, Patient
from infrastructure.logging import get_logger

logger = get_logger(__name__)

OUTBOX_BACKOFF_SECONDS: tuple[int, ...] = (15, 45, 120, 300)
OUTBOX_CLAIM_LEASE_SECONDS: int = 60

OutboxOutcome = Literal[
    "sent",
    "retry_scheduled",
    "dead",
    "bot_blocked",
    "cancelled_recipient",
    "already_processed",
    "not_due_yet",
    "not_found",
]


@dataclass(frozen=True, slots=True)
class DeliverOutboxResult:
    outbox_id: OutboxId
    outcome: OutboxOutcome
    status: str | None
    attempts: int
    next_attempt_at: datetime | None = None
    escalation_id: EscalationId | None = None
    follow_up_outbox_ids: tuple[OutboxId, ...] = ()


def compute_backoff_seconds(
    attempt: int,
    *,
    jitter_fn: Callable[[], float] | None = None,
) -> float:
    idx = max(0, min(attempt - 1, len(OUTBOX_BACKOFF_SECONDS) - 1))
    if jitter_fn is None:
        factor = 0.85 + (secrets.randbelow(301) / 1000.0)
    else:
        factor = max(0.5, min(1.5, float(jitter_fn())))
    return OUTBOX_BACKOFF_SECONDS[idx] * factor


async def deliver_outbox_item(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    channel: ChannelAdapter,
    outbox_id: OutboxId,
    *,
    base_url: str = "http://localhost",
    dispatcher: TaskDispatcher | None = None,
    jitter_fn: Callable[[], float] | None = None,
) -> DeliverOutboxResult:
    """Доставляет сообщение outbox в 3 этапа, не удерживая транзакцию БД на время HTTP-запроса."""
    now = clock.now()
    chat_id: int | None = None
    patient_pseudo_id: PatientPseudoId | None = None
    recipient_type: str = ""
    recipient_id: UUID | None = None
    message: OutboundMessage | None = None

    # Этап 1: короткий захват строки под SKIP LOCKED, проверка получателя и claim lease
    async with uow_factory() as uow:
        box = await uow.session.scalar(
            select(Outbox).where(Outbox.id == outbox_id).with_for_update(skip_locked=True)
        )
        if box is None:
            exists_id = await uow.session.scalar(select(Outbox.id).where(Outbox.id == outbox_id))
            return DeliverOutboxResult(
                outbox_id=outbox_id,
                outcome="not_found" if exists_id is None else "already_processed",
                status=None,
                attempts=0,
            )
        if box.status not in ("pending", "failed"):
            return DeliverOutboxResult(
                outbox_id=outbox_id,
                outcome="already_processed",
                status=box.status,
                attempts=box.attempts,
            )
        if box.next_attempt_at > now:
            return DeliverOutboxResult(
                outbox_id=outbox_id,
                outcome="not_due_yet",
                status=box.status,
                attempts=box.attempts,
                next_attempt_at=box.next_attempt_at,
            )

        if box.recipient_type == "patient":
            patient = await uow.session.get(Patient, box.recipient_id)
            paused_reminder = patient is not None and (
                patient.status == "paused" and box.dedup_key.startswith(("rem:", "nudge:"))
            )
            if (
                patient is None
                or patient.status in ("withdrawn", "unreachable")
                or patient.telegram_user_id is None
                or paused_reminder
            ):
                box.status = "cancelled"
                await uow.commit()
                return DeliverOutboxResult(
                    outbox_id=outbox_id,
                    outcome="cancelled_recipient",
                    status="cancelled",
                    attempts=box.attempts,
                )
            chat_id = patient.telegram_user_id
            patient_pseudo_id = PatientPseudoId(patient.pseudo_id)
        else:
            doctor = await uow.session.get(Doctor, box.recipient_id)
            if doctor is None or not doctor.is_active or doctor.telegram_chat_id is None:
                box.status = "cancelled"
                await uow.commit()
                return DeliverOutboxResult(
                    outbox_id=outbox_id,
                    outcome="cancelled_recipient",
                    status="cancelled",
                    attempts=box.attempts,
                )
            chat_id = doctor.telegram_chat_id

        try:
            message = outbound_message_from_payload(box.payload)
        except ValidationError:
            box.attempts += 1
            box.status = "dead"
            box.last_error_code = "PAYLOAD_INVALID"
            bad_attempts = box.attempts
            await uow.commit()
            logger.error("outbox_payload_invalid", outbox_id=str(outbox_id))
            return DeliverOutboxResult(
                outbox_id=outbox_id,
                outcome="dead",
                status="dead",
                attempts=bad_attempts,
            )

        recipient_type = box.recipient_type
        recipient_id = box.recipient_id
        # Короткий lease (60 сек > 10 сек HTTP-таймаута) исключает параллельный дубль отправки
        box.next_attempt_at = now + timedelta(seconds=OUTBOX_CLAIM_LEASE_SECONDS)
        await uow.commit()

    # Этап 2: сетевой вызов канала строго вне транзакции БД
    delivery_error: ChannelError | None = None
    try:
        await channel.send(chat_id=chat_id, message=message)
    except ChannelError as exc:
        delivery_error = exc
    except Exception as exc:
        logger.warning(
            "outbox_unexpected_delivery_error",
            outbox_id=str(outbox_id),
            error_type=type(exc).__name__,
        )
        delivery_error = TemporaryDeliveryError(
            "Unexpected delivery error.",
            code="UNEXPECTED_DELIVERY_ERROR",
        )

    # Этап 3: фиксация результата под блокировкой строки outbox
    commit_now = clock.now()
    follow_up_outbox_ids: list[OutboxId] = []
    escalation_id: EscalationId | None = None
    outcome: OutboxOutcome
    final_status: str
    final_attempts: int
    final_next_attempt: datetime | None = None

    async with uow_factory() as uow:
        # При 403 сначала блокируем Patient, затем Outbox (общий порядок с /stop и /delete)
        locked_patient: Patient | None = None
        if (
            isinstance(delivery_error, BotBlockedError)
            and recipient_type == "patient"
            and recipient_id is not None
        ):
            locked_patient = await uow.session.scalar(
                select(Patient).where(Patient.id == recipient_id).with_for_update()
            )
        locked_box = await uow.session.scalar(
            select(Outbox).where(Outbox.id == outbox_id).with_for_update()
        )
        if locked_box is None:
            return DeliverOutboxResult(
                outbox_id=outbox_id,
                outcome="not_found",
                status=None,
                attempts=0,
            )
        if locked_box.status not in ("pending", "failed"):
            return DeliverOutboxResult(
                outbox_id=outbox_id,
                outcome="already_processed",
                status=locked_box.status,
                attempts=locked_box.attempts,
            )

        locked_box.attempts += 1
        final_attempts = locked_box.attempts

        if delivery_error is None:
            locked_box.status = "sent"
            locked_box.sent_at = commit_now
            locked_box.last_error_code = None
            append_event_log(
                uow.session,
                now=commit_now,
                actor_type="system",
                patient_pseudo_id=patient_pseudo_id,
                event_type="outbox_sent",
                payload={
                    "outbox_id": str(outbox_id),
                    "recipient_type": locked_box.recipient_type,
                    "attempts": locked_box.attempts,
                },
            )
            outcome = "sent"
            final_status = "sent"
        elif isinstance(delivery_error, BotBlockedError):
            locked_box.status = "dead"
            locked_box.last_error_code = "TG_403"
            if (
                locked_box.recipient_type == "patient"
                and locked_patient is not None
                and locked_patient.status != "withdrawn"
            ):
                locked_patient.status = "unreachable"
                await uow.session.execute(
                    update(Outbox)
                    .where(
                        Outbox.recipient_type == "patient",
                        Outbox.recipient_id == locked_patient.id,
                        Outbox.id != locked_box.id,
                        Outbox.status.in_(("pending", "failed")),
                    )
                    .values(status="cancelled")
                )
                esc_res = await create_escalation_in_tx(
                    uow.session,
                    patient=locked_patient,
                    reason=EscalationReason.UNREACHABLE,
                    level=TriageLevel.CONTACT_DOCTOR,
                    context={"outbox_id": str(outbox_id)},
                    dedup_key=(
                        f"unreachable:{locked_patient.id.hex}:{commit_now.date().isoformat()}"
                    ),
                    now=commit_now,
                    base_url=base_url,
                )
                escalation_id = esc_res.escalation_id
                if esc_res.outbox_id is not None:
                    follow_up_outbox_ids.append(esc_res.outbox_id)
                append_event_log(
                    uow.session,
                    now=commit_now,
                    actor_type="system",
                    patient_pseudo_id=PatientPseudoId(locked_patient.pseudo_id),
                    event_type="patient_unreachable",
                    payload={"outbox_id": str(outbox_id)},
                )
            outcome = "bot_blocked"
            final_status = "dead"
        elif isinstance(delivery_error, (RateLimitError, TemporaryDeliveryError)):
            if isinstance(delivery_error, RateLimitError):
                error_code = "TG_429"
            elif delivery_error.code == "UNEXPECTED_DELIVERY_ERROR":
                error_code = "UNEXPECTED_DELIVERY_ERROR"
            elif delivery_error.status_code is not None:
                error_code = f"TG_{delivery_error.status_code}"
            else:
                error_code = "TG_NETWORK"
            locked_box.last_error_code = error_code

            if locked_box.attempts >= locked_box.max_attempts:
                locked_box.status = "dead"
                if locked_box.recipient_type == "patient":
                    patient_row = await uow.session.get(Patient, locked_box.recipient_id)
                    if (
                        patient_row is not None
                        and patient_row.status != "withdrawn"
                        and patient_row.deleted_at is None
                    ):
                        esc_res = await create_escalation_in_tx(
                            uow.session,
                            patient=patient_row,
                            reason=EscalationReason.DELIVERY_DEAD,
                            level=TriageLevel.CONTACT_DOCTOR,
                            context={
                                "outbox_id": str(outbox_id),
                                "attempts": locked_box.attempts,
                                "error_code": error_code,
                            },
                            dedup_key=f"delivery_dead:{outbox_id.hex}",
                            now=commit_now,
                            base_url=base_url,
                        )
                        escalation_id = esc_res.escalation_id
                        if esc_res.outbox_id is not None:
                            follow_up_outbox_ids.append(esc_res.outbox_id)
                outcome = "dead"
                final_status = "dead"
            else:
                delay_sec = compute_backoff_seconds(locked_box.attempts, jitter_fn=jitter_fn)
                if isinstance(delivery_error, RateLimitError):
                    delay_sec = max(delay_sec, delivery_error.retry_after_sec)
                locked_box.status = "failed"
                locked_box.next_attempt_at = commit_now + timedelta(seconds=delay_sec)
                outcome = "retry_scheduled"
                final_status = "failed"
                final_next_attempt = locked_box.next_attempt_at
        else:
            locked_box.status = "dead"
            locked_box.last_error_code = "TG_400"
            if locked_box.recipient_type == "patient":
                patient_row = await uow.session.get(Patient, locked_box.recipient_id)
                if (
                    patient_row is not None
                    and patient_row.status != "withdrawn"
                    and patient_row.deleted_at is None
                ):
                    esc_res = await create_escalation_in_tx(
                        uow.session,
                        patient=patient_row,
                        reason=EscalationReason.DELIVERY_DEAD,
                        level=TriageLevel.CONTACT_DOCTOR,
                        context={
                            "outbox_id": str(outbox_id),
                            "attempts": locked_box.attempts,
                            "error_code": "TG_400",
                        },
                        dedup_key=f"delivery_dead:{outbox_id.hex}",
                        now=commit_now,
                        base_url=base_url,
                    )
                    escalation_id = esc_res.escalation_id
                    if esc_res.outbox_id is not None:
                        follow_up_outbox_ids.append(esc_res.outbox_id)
            outcome = "dead"
            final_status = "dead"

        await uow.commit()

    if dispatcher is not None:
        for follow_oid in follow_up_outbox_ids:
            await safe_dispatch(
                dispatcher.enqueue_deliver_outbox(follow_oid),
                task_name="deliver_outbox",
            )

    logger.info(
        "outbox_delivery_processed",
        outbox_id=str(outbox_id),
        outcome=outcome,
        attempts=final_attempts,
    )
    return DeliverOutboxResult(
        outbox_id=outbox_id,
        outcome=outcome,
        status=final_status,
        attempts=final_attempts,
        next_attempt_at=final_next_attempt,
        escalation_id=escalation_id,
        follow_up_outbox_ids=tuple(follow_up_outbox_ids),
    )


__all__ = [
    "OUTBOX_BACKOFF_SECONDS",
    "OUTBOX_CLAIM_LEASE_SECONDS",
    "DeliverOutboxResult",
    "OutboxOutcome",
    "compute_backoff_seconds",
    "deliver_outbox_item",
]
