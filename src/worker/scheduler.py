from __future__ import annotations

import importlib

from taskiq import AsyncBroker, ScheduledTask, ScheduleSource, TaskiqScheduler
from taskiq.schedule_sources import LabelScheduleSource
from taskiq.serializers import JSONSerializer

from infrastructure.config import Settings, get_settings
from infrastructure.logging import configure_logging
from worker.broker import SCHEDULE_PREFIX, broker, ensure_taskiq_redis_compat


class InMemoryScheduleSource(ScheduleSource):
    def __init__(self) -> None:
        self._schedules: dict[str, ScheduledTask] = {}

    async def add_schedule(self, schedule: ScheduledTask) -> None:
        self._schedules[schedule.schedule_id] = schedule

    async def delete_schedule(self, schedule_id: str) -> None:
        self._schedules.pop(schedule_id, None)

    async def get_schedules(self) -> list[ScheduledTask]:
        return list(self._schedules.values())

    async def post_send(self, task: ScheduledTask) -> None:
        if task.time is not None:
            self._schedules.pop(task.schedule_id, None)


def create_redis_schedule_source(
    redis_url: str,
    *,
    prefix: str = SCHEDULE_PREFIX,
) -> ScheduleSource:
    ensure_taskiq_redis_compat()
    from taskiq_redis import ListRedisScheduleSource

    return ListRedisScheduleSource(url=redis_url, prefix=prefix, serializer=JSONSerializer())


def create_schedule_source(settings: Settings | None = None) -> ScheduleSource:
    cfg = settings if settings is not None else get_settings()
    if cfg.app_env == "test":
        return InMemoryScheduleSource()
    return create_redis_schedule_source(cfg.redis_url)


def create_scheduler(
    broker_instance: AsyncBroker,
    source: ScheduleSource | None = None,
    settings: Settings | None = None,
) -> TaskiqScheduler:
    cfg = settings if settings is not None else get_settings()
    if cfg.app_env != "test":
        configure_logging(cfg.log_level)
    importlib.import_module("worker.tasks")
    resolved_source = source if source is not None else create_schedule_source(cfg)
    return TaskiqScheduler(
        broker=broker_instance,
        sources=[LabelScheduleSource(broker_instance), resolved_source],
    )


schedule_source: ScheduleSource = create_schedule_source()
scheduler: TaskiqScheduler = create_scheduler(broker, schedule_source)


__all__ = [
    "InMemoryScheduleSource",
    "broker",
    "create_redis_schedule_source",
    "create_schedule_source",
    "create_scheduler",
    "schedule_source",
    "scheduler",
]
