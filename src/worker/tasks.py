from __future__ import annotations

import importlib
from datetime import datetime
from uuid import UUID

from taskiq import AcknowledgeType, ScheduleSource

from application.escalations import check_consultation_sla_timeout
from application.outbox import deliver_outbox_item
from application.reminders import close_expired_window, dispatch_due_reminder, materialize_all
from domain.ids import ConsultationId, LlmArtifactId, OccurrenceId, OutboxId
from infrastructure.clock import Clock
from infrastructure.logging import get_logger
from worker._maintenance import (
    CleanupSummary,
    SweepSummary,
    run_cleanup_and_retention,
    sweep_pending_work_once,
)
from worker.broker import broker, get_worker_runtime

logger = get_logger(__name__)


@broker.task(
    task_name="worker.tasks:materialize_reminders",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
    schedule=[{"cron": "*/15 * * * *"}],
)
async def materialize_reminders() -> int:
    rt = get_worker_runtime()
    res = await materialize_all(rt.uow_factory, rt.clock, dispatcher=rt.dispatcher)
    return res.created_occurrences


@broker.task(
    task_name="worker.tasks:send_reminder",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
)
async def send_reminder(occurrence_id: str) -> str:
    rt = get_worker_runtime()
    res = await dispatch_due_reminder(
        rt.uow_factory,
        rt.clock,
        OccurrenceId(UUID(occurrence_id)),
        base_url=rt.settings.app_base_url,
        dispatcher=rt.dispatcher,
    )
    return res.outcome


@broker.task(
    task_name="worker.tasks:deliver_outbox",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
)
async def deliver_outbox(outbox_id: str) -> str:
    rt = get_worker_runtime()
    res = await deliver_outbox_item(
        rt.uow_factory,
        rt.clock,
        rt.channel,
        OutboxId(UUID(outbox_id)),
        base_url=rt.settings.app_base_url,
        dispatcher=rt.dispatcher,
    )
    return res.outcome


@broker.task(
    task_name="worker.tasks:close_window",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
)
async def close_window(occurrence_id: str) -> bool:
    rt = get_worker_runtime()
    res = await close_expired_window(
        rt.uow_factory,
        rt.clock,
        OccurrenceId(UUID(occurrence_id)),
        base_url=rt.settings.app_base_url,
        dispatcher=rt.dispatcher,
    )
    return res.closed


@broker.task(
    task_name="worker.tasks:check_consultation_sla",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
)
async def check_consultation_sla(consultation_id: str) -> bool:
    rt = get_worker_runtime()
    res = await check_consultation_sla_timeout(
        rt.uow_factory,
        rt.clock,
        consultation_id=ConsultationId(UUID(consultation_id)),
        base_url=rt.settings.app_base_url,
        dispatcher=rt.dispatcher,
    )
    return res.escalated


@broker.task(
    task_name="worker.tasks:sweep_pending_work",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
    schedule=[{"cron": "* * * * *"}],
)
async def sweep_pending_work() -> int:
    rt = get_worker_runtime()
    summary = await sweep_pending_work_once(rt.uow_factory, rt.clock, rt.dispatcher)
    return (
        summary.due_reminders
        + summary.expired_windows
        + summary.pending_outbox
        + summary.overdue_sla
        + summary.pending_llm_artifacts
    )


@broker.task(
    task_name="worker.tasks:cleanup_and_retention",
    ack_type=AcknowledgeType.WHEN_EXECUTED.value,
    schedule=[{"cron": "0 3 * * *"}],
)
async def cleanup_and_retention() -> int:
    rt = get_worker_runtime()
    summary = await run_cleanup_and_retention(
        rt.uow_factory,
        rt.clock,
        retention_days=rt.settings.retention_days,
        storage=rt.storage,
    )
    return summary.deleted_dedup + summary.deleted_sessions + summary.erased_patients


class TaskiqTaskDispatcher:
    def __init__(self, schedule_source: ScheduleSource, clock: Clock) -> None:
        self._schedule_source = schedule_source
        self._clock = clock

    async def enqueue_deliver_outbox(self, outbox_id: OutboxId) -> None:
        await deliver_outbox.kiq(str(outbox_id))

    async def enqueue_materialize_reminders(self) -> None:
        await materialize_reminders.kiq()

    async def enqueue_send_reminder(self, occurrence_id: OccurrenceId) -> None:
        await send_reminder.kiq(str(occurrence_id))

    async def enqueue_close_window(self, occurrence_id: OccurrenceId) -> None:
        await close_window.kiq(str(occurrence_id))

    async def enqueue_check_consultation_sla(self, consultation_id: ConsultationId) -> None:
        await check_consultation_sla.kiq(str(consultation_id))

    async def enqueue_llm_artifact(self, artifact_id: LlmArtifactId) -> None:
        task = broker.find_task("worker.llm_tasks:generate_llm_artifact")
        if task is None:
            importlib.import_module("worker.llm_tasks")
            task = broker.find_task("worker.llm_tasks:generate_llm_artifact")
        if task is None:
            logger.info("llm_task_not_registered", artifact_id=str(artifact_id))
            return None
        await task.kiq(str(artifact_id))

    async def schedule_send_reminder(
        self,
        occurrence_id: OccurrenceId,
        run_at: datetime,
    ) -> None:
        if run_at <= self._clock.now():
            await send_reminder.kiq(str(occurrence_id))
            return
        await send_reminder.schedule_by_time(self._schedule_source, run_at, str(occurrence_id))

    async def schedule_close_window(
        self,
        occurrence_id: OccurrenceId,
        run_at: datetime,
    ) -> None:
        if run_at <= self._clock.now():
            await close_window.kiq(str(occurrence_id))
            return
        await close_window.schedule_by_time(self._schedule_source, run_at, str(occurrence_id))

    async def schedule_consultation_sla(
        self,
        consultation_id: ConsultationId,
        run_at: datetime,
    ) -> None:
        if run_at <= self._clock.now():
            await check_consultation_sla.kiq(str(consultation_id))
            return
        await check_consultation_sla.schedule_by_time(
            self._schedule_source,
            run_at,
            str(consultation_id),
        )


__all__ = [
    "CleanupSummary",
    "SweepSummary",
    "TaskiqTaskDispatcher",
    "check_consultation_sla",
    "cleanup_and_retention",
    "close_window",
    "deliver_outbox",
    "materialize_reminders",
    "run_cleanup_and_retention",
    "send_reminder",
    "sweep_pending_work",
    "sweep_pending_work_once",
]
