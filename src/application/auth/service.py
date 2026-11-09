from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from application.audit import append_doctor_audit
from application.auth._store import AuthStorePort, RedisAuthStore, hash_token
from application.auth._telegram_bind import (
    DOCTOR_BIND_KEY_PREFIX,
    DoctorTelegramBinder,
    TelegramBindTokenResult,
    bind_doctor_telegram,
    create_telegram_bind_token,
)
from application.uow import UnitOfWorkFactory
from domain.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    RateLimitExceededError,
    UnauthorizedError,
    ValidationError,
)
from domain.ids import DoctorId, DoctorSessionId
from infrastructure.clock import Clock
from infrastructure.db.models import Doctor, DoctorSession
from infrastructure.logging import get_logger

logger = get_logger(__name__)

MIN_PASSWORD_LEN: int = 8
MAX_PASSWORD_LEN: int = 128
LOGIN_RATE_LIMIT_MAX: int = 5
LOGIN_IP_RATE_LIMIT_MAX: int = 20
LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = 60
LOGIN_RL_KEY_PREFIX: str = "adh:rl:login:"

_PASSWORD_HASHER = PasswordHasher()
_DUMMY_PASSWORD_HASH: str = _PASSWORD_HASHER.hash("timing-guard-placeholder")


@dataclass(frozen=True, slots=True)
class DoctorProfile:
    id: DoctorId
    name: str
    email: str
    telegram_bound: bool
    llm_enabled: bool
    is_active: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AuthenticatedSession:
    session_id: DoctorSessionId
    doctor: DoctorProfile
    csrf_token: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class LoginResult:
    doctor: DoctorProfile
    session_id: DoctorSessionId
    raw_session_token: str
    csrf_token: str
    expires_at: datetime


def hash_password(password: str) -> str:
    if (
        not isinstance(password, str)
        or not (MIN_PASSWORD_LEN <= len(password) <= MAX_PASSWORD_LEN)
        or password.strip() == ""
    ):
        raise ValidationError(
            f"Password must be between {MIN_PASSWORD_LEN} and {MAX_PASSWORD_LEN} characters."
        )
    return _PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Проверяет пароль по Argon2id-хешу без выброса исключений при несовпадении."""
    try:
        return bool(_PASSWORD_HASHER.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _normalize_email(email: str) -> str:
    if not isinstance(email, str):
        raise ValidationError("Invalid email address.")
    clean = email.strip().lower()
    if not (3 <= len(clean) <= 255) or any(ch.isspace() for ch in clean):
        raise ValidationError("Invalid email address.")
    parts = clean.split("@")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValidationError("Invalid email address.")
    return clean


def _to_profile(doctor: Doctor) -> DoctorProfile:
    return DoctorProfile(
        id=DoctorId(doctor.id),
        name=doctor.name,
        email=doctor.email,
        telegram_bound=doctor.telegram_chat_id is not None,
        llm_enabled=doctor.llm_enabled,
        is_active=doctor.is_active,
        created_at=doctor.created_at,
    )


async def create_doctor(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, name: str, email: str, password: str
) -> DoctorProfile:
    clean_name = name.strip() if isinstance(name, str) else ""
    if not (1 <= len(clean_name) <= 120):
        raise ValidationError("Doctor name must be between 1 and 120 characters.")
    clean_email = _normalize_email(email)
    pw_hash = await asyncio.to_thread(hash_password, password)

    now = clock.now()
    doc_id = DoctorId(uuid4())
    async with uow_factory() as uow:
        doctor = Doctor(
            id=doc_id,
            name=clean_name,
            email=clean_email,
            password_hash=pw_hash,
            telegram_chat_id=None,
            llm_enabled=False,
            is_active=True,
            created_at=now,
        )
        uow.session.add(doctor)
        try:
            await uow.flush()
        except IntegrityError as exc:
            raise ConflictError("Doctor with this email already exists.") from exc
        append_doctor_audit(
            uow.session,
            now=now,
            doctor_id=doc_id,
            actor_kind="admin_cli",
            action="create_doctor",
            entity="doctor",
            entity_id=doc_id,
        )
        profile = _to_profile(doctor)
        await uow.commit()
    return profile


async def login(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    auth_store: AuthStorePort,
    *,
    email: str,
    password: str,
    client_ip: str,
    session_ttl_hours: int = 24,
) -> LoginResult:
    if isinstance(session_ttl_hours, bool) or session_ttl_hours < 1:
        raise ValidationError("session_ttl_hours must be an integer >= 1.")
    if not isinstance(password, str) or password == "" or len(password) > MAX_PASSWORD_LEN:
        raise ValidationError("Invalid password length.")
    clean_email = _normalize_email(email)
    norm_ip = client_ip.strip().lower() or "unknown"
    rl_key = f"{LOGIN_RL_KEY_PREFIX}{norm_ip}:{clean_email}"
    rl_ip_key = f"{LOGIN_RL_KEY_PREFIX}ip:{norm_ip}"

    try:
        attempts = await auth_store.increment_window(
            rl_key, window_seconds=LOGIN_RATE_LIMIT_WINDOW_SECONDS
        )
        ip_attempts = await auth_store.increment_window(
            rl_ip_key, window_seconds=LOGIN_RATE_LIMIT_WINDOW_SECONDS
        )
    except Exception as exc:
        logger.error("auth_store_unavailable", error_type=type(exc).__name__)
        raise DomainError("Authentication store unavailable.", code="SERVICE_UNAVAILABLE") from exc

    if attempts > LOGIN_RATE_LIMIT_MAX or ip_attempts > LOGIN_IP_RATE_LIMIT_MAX:
        logger.warning("auth_login_rate_limited", retry_after=LOGIN_RATE_LIMIT_WINDOW_SECONDS)
        raise RateLimitExceededError(
            "Too many login attempts. Try again later.",
            details={"retry_after_seconds": LOGIN_RATE_LIMIT_WINDOW_SECONDS},
        )

    async with uow_factory() as uow:
        row = (
            await uow.session.execute(
                select(Doctor.id, Doctor.password_hash, Doctor.is_active).where(
                    Doctor.email == clean_email
                )
            )
        ).first()
        candidate: tuple[UUID, str, bool] | None = (row[0], row[1], row[2]) if row else None

    # Проверка Argon2id идёт вне транзакции БД; фиктивный хеш выравнивает время ответа
    if candidate is None or not candidate[2]:
        await asyncio.to_thread(verify_password, _DUMMY_PASSWORD_HASH, password)
        logger.info("auth_login_failed", reason="invalid_credentials")
        raise UnauthorizedError("Invalid credentials.")

    doc_uuid, pw_hash, _ = candidate
    if not await asyncio.to_thread(verify_password, pw_hash, password):
        logger.info("auth_login_failed", reason="invalid_credentials")
        raise UnauthorizedError("Invalid credentials.")

    raw_session = secrets.token_urlsafe(32)
    csrf_token = secrets.token_hex(32)
    now = clock.now()
    expires_at = now + timedelta(hours=session_ttl_hours)
    session_id = DoctorSessionId(uuid4())

    async with uow_factory() as uow:
        doctor = await uow.session.scalar(
            select(Doctor).where(Doctor.id == doc_uuid).with_for_update()
        )
        if doctor is None or not doctor.is_active:
            logger.info("auth_login_failed", reason="inactive_account")
            raise UnauthorizedError("Invalid credentials.")
        uow.session.add(
            DoctorSession(
                id=session_id,
                doctor_id=doctor.id,
                token_hash=hash_token(raw_session),
                csrf_token=csrf_token,
                expires_at=expires_at,
                revoked_at=None,
                created_at=now,
            )
        )
        append_doctor_audit(
            uow.session,
            now=now,
            doctor_id=DoctorId(doctor.id),
            actor_kind="doctor",
            action="login",
            entity="doctor_session",
            entity_id=session_id,
        )
        profile = _to_profile(doctor)
        await uow.commit()

    return LoginResult(profile, session_id, raw_session, csrf_token, expires_at)


async def resolve_session(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, raw_session_token: str
) -> AuthenticatedSession:
    if not raw_session_token or not raw_session_token.strip():
        raise UnauthorizedError("Authentication required.")
    now, token_hash = clock.now(), hash_token(raw_session_token)
    async with uow_factory() as uow:
        row = (
            await uow.session.execute(
                select(DoctorSession, Doctor)
                .join(Doctor, DoctorSession.doctor_id == Doctor.id)
                .where(DoctorSession.token_hash == token_hash)
            )
        ).first()
        if row is None:
            logger.info("auth_session_rejected", reason="not_found")
            raise UnauthorizedError("Invalid or expired session.")
        ds, doc = row
        if ds.revoked_at is not None or ds.expires_at <= now or not doc.is_active:
            logger.info("auth_session_rejected", reason="revoked_or_expired")
            raise UnauthorizedError("Invalid or expired session.")
        return AuthenticatedSession(
            DoctorSessionId(ds.id), _to_profile(doc), ds.csrf_token, ds.expires_at
        )


async def logout(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    session_id: DoctorSessionId,
    doctor_id: DoctorId,
) -> bool:
    """Идемпотентно отзывает активную сессию врача."""
    async with uow_factory() as uow:
        ds = await uow.session.scalar(
            select(DoctorSession)
            .where(DoctorSession.id == session_id, DoctorSession.doctor_id == doctor_id)
            .with_for_update()
        )
        if ds is None or ds.revoked_at is not None:
            return False
        now = clock.now()
        ds.revoked_at = now
        append_doctor_audit(
            uow.session,
            now=now,
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="logout",
            entity="doctor_session",
            entity_id=session_id,
        )
        await uow.commit()
    return True


async def update_doctor_settings(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, doctor_id: DoctorId, llm_enabled: bool
) -> DoctorProfile:
    if not isinstance(llm_enabled, bool):
        raise ValidationError("llm_enabled must be a boolean.")
    async with uow_factory() as uow:
        doctor = await uow.session.scalar(
            select(Doctor)
            .where(Doctor.id == doctor_id, Doctor.is_active.is_(True))
            .with_for_update()
        )
        if doctor is None:
            raise NotFoundError("Doctor not found.")
        doctor.llm_enabled = llm_enabled
        append_doctor_audit(
            uow.session,
            now=clock.now(),
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="update_doctor_settings",
            entity="doctor",
            entity_id=doctor_id,
        )
        profile = _to_profile(doctor)
        await uow.commit()
    return profile


__all__ = [
    "DOCTOR_BIND_KEY_PREFIX",
    "LOGIN_RATE_LIMIT_MAX",
    "LOGIN_RATE_LIMIT_WINDOW_SECONDS",
    "LOGIN_RL_KEY_PREFIX",
    "MAX_PASSWORD_LEN",
    "MIN_PASSWORD_LEN",
    "AuthStorePort",
    "AuthenticatedSession",
    "DoctorProfile",
    "DoctorTelegramBinder",
    "LoginResult",
    "RedisAuthStore",
    "TelegramBindTokenResult",
    "bind_doctor_telegram",
    "create_doctor",
    "create_telegram_bind_token",
    "hash_password",
    "hash_token",
    "login",
    "logout",
    "resolve_session",
    "update_doctor_settings",
    "verify_password",
]
