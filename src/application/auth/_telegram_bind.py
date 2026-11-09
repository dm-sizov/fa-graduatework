from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from application.audit import append_doctor_audit
from application.auth._store import AuthStorePort, hash_token
from application.dialog.service import DoctorBindResult
from application.uow import UnitOfWorkFactory
from domain.errors import DomainError, NotFoundError, ValidationError
from domain.ids import DoctorId
from infrastructure.clock import Clock
from infrastructure.db.models import Doctor
from infrastructure.logging import get_logger

logger = get_logger(__name__)

DOCTOR_BIND_KEY_PREFIX: str = "adh:docbind:"


@dataclass(frozen=True, slots=True)
class TelegramBindTokenResult:
    bind_url: str
    raw_token: str
    expires_at: datetime


async def create_telegram_bind_token(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    auth_store: AuthStorePort,
    *,
    doctor_id: DoctorId,
    bot_username: str,
    ttl_seconds: int = 900,
) -> TelegramBindTokenResult:
    if isinstance(ttl_seconds, bool) or ttl_seconds < 60:
        raise ValidationError("ttl_seconds must be an integer >= 60.")

    async with uow_factory() as uow:
        exists = await uow.session.scalar(
            select(Doctor.id).where(Doctor.id == doctor_id, Doctor.is_active.is_(True))
        )
        if exists is None:
            raise NotFoundError("Doctor not found.")

    now = clock.now()
    raw_token = secrets.token_urlsafe(24)
    key = f"{DOCTOR_BIND_KEY_PREFIX}{hash_token(raw_token)}"
    try:
        await auth_store.set_ephemeral(key, str(doctor_id), ttl_seconds=ttl_seconds)
    except Exception as exc:
        logger.error("auth_store_unavailable", error_type=type(exc).__name__)
        raise DomainError("Authentication store unavailable.", code="SERVICE_UNAVAILABLE") from exc

    async with uow_factory() as uow:
        append_doctor_audit(
            uow.session,
            now=now,
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="create_telegram_bind_token",
            entity="doctor",
            entity_id=doctor_id,
        )
        await uow.commit()

    clean_bot = bot_username.strip().lstrip("@")
    bind_url = (
        f"https://t.me/{clean_bot}?start=doc_{raw_token}" if clean_bot else f"doc_{raw_token}"
    )
    return TelegramBindTokenResult(bind_url, raw_token, now + timedelta(seconds=ttl_seconds))


async def bind_doctor_telegram(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    auth_store: AuthStorePort,
    *,
    raw_token: str,
    telegram_chat_id: int,
) -> DoctorBindResult:
    """Атомарно потребляет одноразовый токен и привязывает Telegram-чат врача."""
    clean = raw_token.strip()
    if not clean or isinstance(telegram_chat_id, bool) or telegram_chat_id <= 0:
        logger.info("doctor_bind_failed", reason="invalid_input")
        return DoctorBindResult(bound=False)

    try:
        raw_doc_id = await auth_store.pop_ephemeral(f"{DOCTOR_BIND_KEY_PREFIX}{hash_token(clean)}")
    except Exception as exc:
        logger.error("auth_store_unavailable", error_type=type(exc).__name__)
        return DoctorBindResult(bound=False)
    if raw_doc_id is None:
        logger.info("doctor_bind_failed", reason="missing_or_expired")
        return DoctorBindResult(bound=False)
    try:
        doc_uuid = UUID(raw_doc_id)
    except ValueError:
        logger.info("doctor_bind_failed", reason="corrupt_payload")
        return DoctorBindResult(bound=False)

    async with uow_factory() as uow:
        doctor = await uow.session.scalar(
            select(Doctor)
            .where(Doctor.id == doc_uuid, Doctor.is_active.is_(True))
            .with_for_update()
        )
        if doctor is None:
            logger.info("doctor_bind_failed", reason="doctor_not_found")
            return DoctorBindResult(bound=False)
        other = await uow.session.scalar(
            select(Doctor.id).where(
                Doctor.telegram_chat_id == telegram_chat_id, Doctor.id != doc_uuid
            )
        )
        if other is not None:
            logger.info("doctor_bind_failed", reason="chat_already_bound")
            return DoctorBindResult(bound=False)
        doctor.telegram_chat_id = telegram_chat_id
        try:
            await uow.flush()
        except IntegrityError:
            logger.info("doctor_bind_failed", reason="chat_already_bound")
            return DoctorBindResult(bound=False)
        append_doctor_audit(
            uow.session,
            now=clock.now(),
            doctor_id=DoctorId(doc_uuid),
            actor_kind="doctor",
            action="bind_telegram",
            entity="doctor",
            entity_id=doc_uuid,
        )
        doc_name = doctor.name
        await uow.commit()

    return DoctorBindResult(bound=True, doctor_id=DoctorId(doc_uuid), doctor_name=doc_name)


class DoctorTelegramBinder:
    def __init__(
        self, uow_factory: UnitOfWorkFactory, clock: Clock, auth_store: AuthStorePort
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._auth_store = auth_store

    async def bind_doctor_telegram(
        self, *, raw_token: str, telegram_chat_id: int
    ) -> DoctorBindResult:
        return await bind_doctor_telegram(
            self._uow_factory,
            self._clock,
            self._auth_store,
            raw_token=raw_token,
            telegram_chat_id=telegram_chat_id,
        )


__all__ = [
    "DOCTOR_BIND_KEY_PREFIX",
    "DoctorTelegramBinder",
    "TelegramBindTokenResult",
    "bind_doctor_telegram",
    "create_telegram_bind_token",
]
