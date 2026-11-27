from __future__ import annotations

import asyncio
import hmac
from collections.abc import Sequence
from datetime import timedelta

import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher, Router
from aiogram.types import BotCommand, ErrorEvent, Message
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from application.auth import AuthStorePort, DoctorTelegramBinder, RedisAuthStore
from application.dialog import DoctorBindPort
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.handlers import PhotoDownloader, build_default_routers
from bot.middlewares import (
    ActorContextMiddleware,
    CallbackAckMiddleware,
    CorrelationIdMiddleware,
    InboundDedupMiddleware,
)
from i18n import t
from infrastructure.clock import Clock, DemoOffsetClock, SystemClock
from infrastructure.config import Settings, get_settings
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.logging import configure_logging, get_logger
from infrastructure.storage import AttachmentStorage
from worker.scheduler import broker, schedule_source
from worker.tasks import TaskiqTaskDispatcher

logger = get_logger(__name__)

WEBHOOK_PORT: int = 8001
DEFAULT_WEBHOOK_PATH: str = "/webhook/telegram"

BOT_COMMANDS: tuple[BotCommand, ...] = (
    BotCommand(command="plan", description="План лечения на ближайшие дни"),
    BotCommand(command="checkin", description="Пройти опрос самочувствия"),
    BotCommand(command="metrics", description="Внести показатель здоровья"),
    BotCommand(command="visit", description="Оценить, нужен ли визит к врачу"),
    BotCommand(command="progress", description="Прогресс и последние показатели"),
    BotCommand(command="faq", description="Частые вопросы и памятки"),
    BotCommand(command="ask", description="Написать несрочный вопрос врачу"),
    BotCommand(command="settings", description="Настройки уведомлений и времени"),
    BotCommand(command="pause", description="Приостановить или возобновить напоминания"),
    BotCommand(command="cancel", description="Отменить текущее действие"),
    BotCommand(command="help", description="Справка по командам бота"),
    BotCommand(command="stop", description="Отозвать согласие и остановить напоминания"),
    BotCommand(command="delete", description="Удалить личные данные"),
)


async def register_bot_commands(bot: Bot) -> None:
    """Регистрирует список команд бота в Telegram без падения при ошибке сети."""
    try:
        await bot.set_my_commands(list(BOT_COMMANDS))
    except Exception as exc:
        logger.warning("telegram_set_my_commands_failed", error_type=type(exc).__name__)


def verify_webhook_secret(header_value: str | None, expected_secret: str) -> bool:
    """Проверяет X-Telegram-Bot-Api-Secret-Token, отклоняя пустой секрет или заголовок."""
    if not expected_secret or not header_value:
        return False
    return hmac.compare_digest(header_value.encode("utf-8"), expected_secret.encode("utf-8"))


class SecureWebhookRequestHandler(SimpleRequestHandler):
    """Переопределяет verify_secret из aiogram, чтобы пустой секрет всегда отклонялся."""

    def verify_secret(self, telegram_secret_token: str, bot: Bot) -> bool:
        expected = self.secret_token or ""
        valid = verify_webhook_secret(telegram_secret_token, expected)
        if not valid:
            logger.warning("telegram_webhook_secret_rejected")
        return valid


async def _on_dispatcher_error(event: ErrorEvent) -> bool:
    """Перехватывает необработанные исключения хендлеров без утечки PII в логи."""
    logger.error("telegram_handler_error", error_type=type(event.exception).__name__)
    upd = event.update
    msg: Message | None = None
    if upd.message is not None:
        msg = upd.message
    elif upd.callback_query is not None and isinstance(upd.callback_query.message, Message):
        msg = upd.callback_query.message
    if msg is not None:
        try:
            await msg.answer(t("error_generic"))
        except Exception:
            logger.warning("telegram_error_reply_failed")
    return True


def create_dispatcher(
    *,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
    storage: AttachmentStorage,
    settings: Settings,
    routers: Sequence[Router] | None = None,
    doctor_binder: DoctorBindPort | None = None,
    photo_downloader: PhotoDownloader | None = None,
) -> Dispatcher:
    dp = Dispatcher()
    dp.update.outer_middleware(CorrelationIdMiddleware())
    dp.update.outer_middleware(InboundDedupMiddleware(uow_factory, clock))
    dp.update.outer_middleware(
        ActorContextMiddleware(
            uow_factory=uow_factory,
            clock=clock,
            dispatcher=dispatcher,
            storage=storage,
            settings=settings,
            doctor_binder=doctor_binder,
            photo_downloader=photo_downloader,
        )
    )
    dp.callback_query.outer_middleware(CallbackAckMiddleware())
    active_routers = build_default_routers() if routers is None else routers
    for router in active_routers:
        dp.include_router(router)
    dp.errors.register(_on_dispatcher_error)
    return dp


def create_webhook_app(
    dp: Dispatcher,
    bot: Bot,
    *,
    webhook_path: str = DEFAULT_WEBHOOK_PATH,
    secret_token: str,
) -> web.Application:
    if not secret_token.strip():
        raise ValueError("Webhook secret_token must not be empty.")
    app = web.Application()
    handler = SecureWebhookRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=secret_token,
    )
    handler.register(app, path=webhook_path)
    setup_application(app, dp, bot=bot)
    return app


def _resolve_doctor_binder(
    *,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    settings: Settings,
    doctor_binder: DoctorBindPort | None,
) -> tuple[DoctorBindPort, AuthStorePort | None]:
    if doctor_binder is not None:
        return doctor_binder, None
    if not settings.redis_url.strip():
        raise ValueError("REDIS_URL must not be empty.")
    store = RedisAuthStore(
        aioredis.Redis.from_url(
            settings.redis_url,
            socket_timeout=3.0,
            socket_connect_timeout=3.0,
            max_connections=50,
        )
    )
    return DoctorTelegramBinder(uow_factory, clock, store), store


async def run_bot(
    settings: Settings | None = None,
    *,
    routers: Sequence[Router] | None = None,
    doctor_binder: DoctorBindPort | None = None,
) -> None:
    cfg = settings if settings is not None else get_settings()
    configure_logging(cfg.log_level)

    token = cfg.telegram_bot_token.get_secret_value().strip()
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN must not be empty.")

    engine = create_engine(cfg.database_url)
    uow_factory = UnitOfWorkFactory(create_session_factory(engine))
    clock: Clock = (
        DemoOffsetClock(timedelta(seconds=cfg.demo_clock_offset_seconds))
        if cfg.demo_clock_offset_seconds != 0
        else SystemClock()
    )
    task_dispatcher = TaskiqTaskDispatcher(schedule_source, clock)
    storage = AttachmentStorage(cfg.uploads_dir)
    resolved_binder, owned_auth_store = _resolve_doctor_binder(
        uow_factory=uow_factory,
        clock=clock,
        settings=cfg,
        doctor_binder=doctor_binder,
    )
    dp = create_dispatcher(
        uow_factory=uow_factory,
        clock=clock,
        dispatcher=task_dispatcher,
        storage=storage,
        settings=cfg,
        routers=routers,
        doctor_binder=resolved_binder,
    )
    bot = Bot(token=token)

    try:
        await register_bot_commands(bot)
        if cfg.telegram_mode == "polling":
            logger.info("telegram_bot_starting", mode="polling")
            await bot.delete_webhook(drop_pending_updates=False)
            await dp.start_polling(bot)
        else:
            secret = cfg.telegram_webhook_secret.get_secret_value().strip()
            webhook_url = cfg.telegram_webhook_url.strip()
            if not secret or not webhook_url:
                raise ValueError(
                    "TELEGRAM_WEBHOOK_SECRET and TELEGRAM_WEBHOOK_URL are required in webhook mode."
                )
            app = create_webhook_app(
                dp,
                bot,
                webhook_path=DEFAULT_WEBHOOK_PATH,
                secret_token=secret,
            )
            await bot.set_webhook(url=webhook_url, secret_token=secret)
            runner = web.AppRunner(app)
            await runner.setup()
            # host=None привязывает ко всем интерфейсам контейнера без явного 0.0.0.0.
            site = web.TCPSite(runner, host=None, port=WEBHOOK_PORT)
            logger.info("telegram_bot_starting", mode="webhook", port=WEBHOOK_PORT)
            await site.start()
            try:
                await asyncio.Event().wait()
            finally:
                await runner.cleanup()
    finally:
        await bot.session.close()
        if owned_auth_store is not None:
            await owned_auth_store.aclose()
        await schedule_source.shutdown()
        await broker.shutdown()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_bot())


__all__ = [
    "BOT_COMMANDS",
    "DEFAULT_WEBHOOK_PATH",
    "WEBHOOK_PORT",
    "SecureWebhookRequestHandler",
    "create_dispatcher",
    "create_webhook_app",
    "register_bot_commands",
    "run_bot",
    "verify_webhook_secret",
]
