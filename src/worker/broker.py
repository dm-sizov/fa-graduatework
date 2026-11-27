from __future__ import annotations

import importlib
from dataclasses import dataclass
from datetime import timedelta

import taskiq.compat as taskiq_compat
from aiogram import Bot
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import AsyncBroker, InMemoryBroker, ScheduleSource, TaskiqEvents, TaskiqState

from application.ports import ChannelAdapter, LlmPort, TaskDispatcher
from application.ports.channel import OutboundMessage
from application.uow import UnitOfWorkFactory
from infrastructure.clock import Clock, DemoOffsetClock, SystemClock
from infrastructure.config import Settings, get_settings
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.llm import FakeLlmAdapter, YandexGptAdapter, create_llm_adapter
from infrastructure.logging import configure_logging
from infrastructure.storage import AttachmentStorage
from infrastructure.telegram import FakeChannelAdapter, TelegramChannelAdapter

STREAM_NAME: str = "adh:stream:main"
CONSUMER_GROUP: str = "adh-workers"
SCHEDULE_PREFIX: str = "adh:schedule"


def _compat_model_dump(model: BaseModel) -> dict[str, object]:
    return model.model_dump()


def _compat_model_validate[ModelT: BaseModel](model_cls: type[ModelT], data: object) -> ModelT:
    return model_cls.model_validate(data)


def ensure_taskiq_redis_compat() -> None:
    """Мост совместимости taskiq 0.13 и taskiq-redis 1.0.9 (отсутствуют хелперы pydantic v2)."""
    compat_helpers: tuple[tuple[str, object], ...] = (
        ("model_dump", _compat_model_dump),
        ("model_validate", _compat_model_validate),
    )
    for attr_name, helper in compat_helpers:
        if not hasattr(taskiq_compat, attr_name):
            setattr(taskiq_compat, attr_name, helper)


def create_redis_broker(
    redis_url: str,
    *,
    queue_name: str = STREAM_NAME,
    consumer_group_name: str = CONSUMER_GROUP,
    consumer_name: str | None = None,
    xread_block_ms: int = 2000,
    idle_timeout_ms: int = 60_000,
    maxlen: int = 50_000,
    approximate: bool = True,
    consumer_id: str = "0",
) -> AsyncBroker:
    ensure_taskiq_redis_compat()
    from taskiq_redis import RedisStreamBroker

    return RedisStreamBroker(
        url=redis_url,
        queue_name=queue_name,
        consumer_group_name=consumer_group_name,
        consumer_name=consumer_name,
        consumer_id=consumer_id,
        xread_block=xread_block_ms,
        maxlen=maxlen,
        approximate=approximate,
        idle_timeout=idle_timeout_ms,
    )


def create_broker(
    settings: Settings | None = None,
    *,
    idle_timeout_ms: int = 60_000,
) -> AsyncBroker:
    cfg = settings if settings is not None else get_settings()
    if cfg.app_env == "test":
        return InMemoryBroker()
    return create_redis_broker(cfg.redis_url, idle_timeout_ms=idle_timeout_ms)


broker: AsyncBroker = create_broker()


@dataclass(slots=True)
class WorkerRuntime:
    uow_factory: UnitOfWorkFactory
    clock: Clock
    channel: ChannelAdapter
    dispatcher: TaskDispatcher
    storage: AttachmentStorage
    settings: Settings
    engine: AsyncEngine | None = None
    bot: Bot | None = None
    llm_port: LlmPort | None = None
    schedule_source: ScheduleSource | None = None


_runtime: WorkerRuntime | None = None


def configure_worker_runtime(runtime: WorkerRuntime) -> None:
    global _runtime
    _runtime = runtime


def reset_worker_runtime() -> None:
    global _runtime
    _runtime = None


class _DemoSafeChannelAdapter:
    """Перехватывает синтетические демо-ID из seed.py в non-prod средах без HTTP-запросов."""

    def __init__(
        self,
        inner: ChannelAdapter,
        *,
        demo_id_min: int = 910_000,
        demo_id_max: int = 920_999,
    ) -> None:
        self._inner = inner
        self._demo_id_min = demo_id_min
        self._demo_id_max = demo_id_max

    async def send(self, *, chat_id: int, message: OutboundMessage) -> str | None:
        if self._demo_id_min <= chat_id <= self._demo_id_max:
            return f"demo-{chat_id}"
        return await self._inner.send(chat_id=chat_id, message=message)


def _build_default_runtime(settings: Settings) -> WorkerRuntime:
    engine = create_engine(settings.database_url)
    uow_factory = UnitOfWorkFactory(create_session_factory(engine))
    clock: Clock = (
        DemoOffsetClock(timedelta(seconds=settings.demo_clock_offset_seconds))
        if settings.demo_clock_offset_seconds != 0
        else SystemClock()
    )
    bot_token = settings.telegram_bot_token.get_secret_value().strip()
    bot = Bot(token=bot_token) if bot_token else None
    channel: ChannelAdapter
    if bot is not None:
        tg_adapter: ChannelAdapter = TelegramChannelAdapter(bot)
        channel = _DemoSafeChannelAdapter(tg_adapter) if settings.app_env != "prod" else tg_adapter
    else:
        channel = FakeChannelAdapter()
    from worker.scheduler import schedule_source
    from worker.tasks import TaskiqTaskDispatcher

    llm_port: LlmPort = (
        create_llm_adapter(settings, clock) if settings.llm_enabled else FakeLlmAdapter()
    )
    return WorkerRuntime(
        uow_factory=uow_factory,
        clock=clock,
        channel=channel,
        dispatcher=TaskiqTaskDispatcher(schedule_source, clock),
        storage=AttachmentStorage(settings.uploads_dir),
        settings=settings,
        engine=engine,
        bot=bot,
        llm_port=llm_port,
        schedule_source=schedule_source,
    )


def get_worker_runtime() -> WorkerRuntime:
    global _runtime
    if _runtime is not None:
        return _runtime
    cfg = get_settings()
    if cfg.app_env == "test":
        raise RuntimeError("WorkerRuntime is not configured for test execution.")
    _runtime = _build_default_runtime(cfg)
    return _runtime


def _load_tasks() -> None:
    importlib.import_module("worker.tasks")
    importlib.import_module("worker.llm_tasks")


async def _on_worker_startup(_state: TaskiqState) -> None:
    _load_tasks()
    cfg = get_settings()
    if cfg.app_env != "test":
        configure_logging(cfg.log_level)
    if _runtime is None and cfg.app_env != "test":
        configure_worker_runtime(_build_default_runtime(cfg))


async def _on_worker_shutdown(_state: TaskiqState) -> None:
    global _runtime
    rt = _runtime
    _runtime = None
    if rt is None:
        return
    if isinstance(rt.llm_port, YandexGptAdapter):
        await rt.llm_port.aclose()
    if rt.schedule_source is not None:
        await rt.schedule_source.shutdown()
    if rt.bot is not None:
        await rt.bot.session.close()
    if rt.engine is not None:
        await rt.engine.dispose()


broker.add_event_handler(TaskiqEvents.WORKER_STARTUP, _on_worker_startup)
broker.add_event_handler(TaskiqEvents.WORKER_SHUTDOWN, _on_worker_shutdown)


__all__ = [
    "CONSUMER_GROUP",
    "SCHEDULE_PREFIX",
    "STREAM_NAME",
    "WorkerRuntime",
    "broker",
    "configure_worker_runtime",
    "create_broker",
    "create_redis_broker",
    "ensure_taskiq_redis_compat",
    "get_worker_runtime",
    "reset_worker_runtime",
]
