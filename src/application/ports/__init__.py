from __future__ import annotations

from datetime import datetime
from typing import Protocol

from application.ports.channel import (
    MAX_CALLBACK_DATA_BYTES,
    MAX_MESSAGE_TEXT_LEN,
    BotBlockedError,
    ChannelAdapter,
    ChannelError,
    InlineButton,
    OutboundMessage,
    ParseMode,
    RateLimitError,
    TemporaryDeliveryError,
    outbound_message_from_payload,
    to_outbox_payload,
)
from application.ports.llm import (
    LlmCircuitOpenError,
    LlmError,
    LlmPort,
    LlmRequest,
    LlmResponse,
    LlmRole,
    LlmTimeoutError,
    LlmUnavailableError,
)
from domain.ids import ConsultationId, LlmArtifactId, OccurrenceId, OutboxId


class TaskDispatcher(Protocol):
    """Порт постановки фоновых задач после коммита транзакции БД."""

    async def enqueue_deliver_outbox(self, outbox_id: OutboxId) -> None: ...

    async def enqueue_materialize_reminders(self) -> None: ...

    async def enqueue_send_reminder(self, occurrence_id: OccurrenceId) -> None: ...

    async def enqueue_close_window(self, occurrence_id: OccurrenceId) -> None: ...

    async def enqueue_check_consultation_sla(self, consultation_id: ConsultationId) -> None: ...

    async def enqueue_llm_artifact(self, artifact_id: LlmArtifactId) -> None: ...

    async def schedule_send_reminder(
        self,
        occurrence_id: OccurrenceId,
        run_at: datetime,
    ) -> None: ...

    async def schedule_close_window(
        self,
        occurrence_id: OccurrenceId,
        run_at: datetime,
    ) -> None: ...

    async def schedule_consultation_sla(
        self,
        consultation_id: ConsultationId,
        run_at: datetime,
    ) -> None: ...


class NullTaskDispatcher:
    """Заглушка диспетчера для unit-тестов и имитации сбоя до отправки в брокер."""

    async def enqueue_deliver_outbox(self, outbox_id: OutboxId) -> None:
        return None

    async def enqueue_materialize_reminders(self) -> None:
        return None

    async def enqueue_send_reminder(self, occurrence_id: OccurrenceId) -> None:
        return None

    async def enqueue_close_window(self, occurrence_id: OccurrenceId) -> None:
        return None

    async def enqueue_check_consultation_sla(self, consultation_id: ConsultationId) -> None:
        return None

    async def enqueue_llm_artifact(self, artifact_id: LlmArtifactId) -> None:
        return None

    async def schedule_send_reminder(
        self,
        occurrence_id: OccurrenceId,
        run_at: datetime,
    ) -> None:
        return None

    async def schedule_close_window(
        self,
        occurrence_id: OccurrenceId,
        run_at: datetime,
    ) -> None:
        return None

    async def schedule_consultation_sla(
        self,
        consultation_id: ConsultationId,
        run_at: datetime,
    ) -> None:
        return None


__all__ = [
    "MAX_CALLBACK_DATA_BYTES",
    "MAX_MESSAGE_TEXT_LEN",
    "BotBlockedError",
    "ChannelAdapter",
    "ChannelError",
    "InlineButton",
    "LlmCircuitOpenError",
    "LlmError",
    "LlmPort",
    "LlmRequest",
    "LlmResponse",
    "LlmRole",
    "LlmTimeoutError",
    "LlmUnavailableError",
    "NullTaskDispatcher",
    "OutboundMessage",
    "ParseMode",
    "RateLimitError",
    "TaskDispatcher",
    "TemporaryDeliveryError",
    "outbound_message_from_payload",
    "to_outbox_payload",
]
