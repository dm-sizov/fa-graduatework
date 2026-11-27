from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, TelegramObject, Update
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from application.dialog import DoctorBindPort
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.ids import DoctorId, PatientId, PatientPseudoId
from infrastructure.clock import Clock
from infrastructure.config import Settings
from infrastructure.db.models import Doctor, InboundDedup, Patient
from infrastructure.logging import bind_correlation_id, get_logger
from infrastructure.storage import AttachmentStorage

if TYPE_CHECKING:
    from bot.handlers._common import PhotoDownloader

logger = get_logger(__name__)

HandlerFn = Callable[[TelegramObject, dict[str, object]], Awaitable[object]]


@dataclass(frozen=True, slots=True)
class ActorContext:
    telegram_user_id: int | None
    patient_id: PatientId | None
    patient_pseudo_id: PatientPseudoId | None
    patient_status: str | None
    doctor_id: DoctorId | None


def _extract_telegram_user_id(event: TelegramObject) -> int | None:
    if not isinstance(event, Update):
        return None
    if event.message is not None and event.message.from_user is not None:
        return event.message.from_user.id
    if event.edited_message is not None and event.edited_message.from_user is not None:
        return event.edited_message.from_user.id
    if event.callback_query is not None and event.callback_query.from_user is not None:
        return event.callback_query.from_user.id
    if event.my_chat_member is not None and event.my_chat_member.from_user is not None:
        return event.my_chat_member.from_user.id
    return None


class CallbackAckMiddleware(BaseMiddleware):
    """Подтверждает callback-запрос до запуска хендлера и БД-логики."""

    async def __call__(
        self,
        handler: HandlerFn,
        event: TelegramObject,
        data: dict[str, object],
    ) -> object:
        if isinstance(event, CallbackQuery):
            try:
                await event.answer()
            except TelegramBadRequest as exc:
                logger.warning("telegram_callback_ack_failed", error_type=type(exc).__name__)
        return await handler(event, data)


class CorrelationIdMiddleware(BaseMiddleware):
    """Привязывает уникальный correlation_id на время обработки апдейта Telegram."""

    async def __call__(
        self,
        handler: HandlerFn,
        event: TelegramObject,
        data: dict[str, object],
    ) -> object:
        correlation_id = uuid4().hex
        data["correlation_id"] = correlation_id
        with bind_correlation_id(correlation_id):
            return await handler(event, data)


class InboundDedupMiddleware(BaseMiddleware):
    """Отбрасывает повторные апдейты Telegram по первичному ключу inbound_dedup."""

    def __init__(self, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def __call__(
        self,
        handler: HandlerFn,
        event: TelegramObject,
        data: dict[str, object],
    ) -> object:
        if isinstance(event, Update):
            now = self._clock.now()
            async with self._uow_factory() as uow:
                inserted = await uow.session.scalar(
                    postgresql.insert(InboundDedup)
                    .values(update_id=event.update_id, received_at=now)
                    .on_conflict_do_nothing(index_elements=["update_id"])
                    .returning(InboundDedup.update_id)
                )
                await uow.commit()
            if inserted is None:
                logger.info("inbound_update_deduplicated", update_id=event.update_id)
                return None
        return await handler(event, data)


class ActorContextMiddleware(BaseMiddleware):
    """Загружает контекст пациента/врача из БД и передаёт зависимости в хендлеры."""

    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        dispatcher: TaskDispatcher,
        storage: AttachmentStorage,
        settings: Settings,
        doctor_binder: DoctorBindPort | None = None,
        photo_downloader: PhotoDownloader | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._dispatcher = dispatcher
        self._storage = storage
        self._settings = settings
        self._doctor_binder = doctor_binder
        self._photo_downloader = photo_downloader

    async def __call__(
        self,
        handler: HandlerFn,
        event: TelegramObject,
        data: dict[str, object],
    ) -> object:
        tg_user_id = _extract_telegram_user_id(event)
        patient_id: PatientId | None = None
        patient_pseudo_id: PatientPseudoId | None = None
        patient_status: str | None = None
        doctor_id: DoctorId | None = None

        if tg_user_id is not None:
            async with self._uow_factory() as uow:
                patient = await uow.session.scalar(
                    select(Patient).where(
                        Patient.telegram_user_id == tg_user_id,
                        Patient.deleted_at.is_(None),
                    )
                )
                if patient is not None:
                    if patient.status == "unreachable":
                        patient.status = "active"
                        await uow.commit()
                    patient_id = PatientId(patient.id)
                    patient_pseudo_id = PatientPseudoId(patient.pseudo_id)
                    patient_status = patient.status
                doctor = await uow.session.scalar(
                    select(Doctor).where(
                        Doctor.telegram_chat_id == tg_user_id,
                        Doctor.is_active.is_(True),
                    )
                )
                if doctor is not None:
                    doctor_id = DoctorId(doctor.id)

        data["actor"] = ActorContext(
            telegram_user_id=tg_user_id,
            patient_id=patient_id,
            patient_pseudo_id=patient_pseudo_id,
            patient_status=patient_status,
            doctor_id=doctor_id,
        )
        data["uow_factory"] = self._uow_factory
        data["clock"] = self._clock
        data["dispatcher"] = self._dispatcher
        data["storage"] = self._storage
        data["settings"] = self._settings
        data["doctor_binder"] = self._doctor_binder
        data["photo_downloader"] = self._photo_downloader
        return await handler(event, data)


__all__ = [
    "ActorContext",
    "ActorContextMiddleware",
    "CallbackAckMiddleware",
    "CorrelationIdMiddleware",
    "InboundDedupMiddleware",
]
