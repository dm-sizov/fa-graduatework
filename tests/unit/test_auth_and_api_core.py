from __future__ import annotations

import ast
import logging as stdlib_logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import Annotated, cast
from uuid import UUID, uuid4

import httpx
import pytest
import redis.asyncio as aioredis
import structlog
from fastapi import APIRouter, Depends, Request
from pydantic import SecretStr, ValidationError as PydanticValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.dml import Update
from sqlalchemy.sql.selectable import Select

import api.app as api_app
import api.schemas as api_schemas
import infrastructure.db.session as db_session
import worker.broker as worker_broker_mod
import worker.scheduler as worker_sched_mod
from api.app import create_app
from api.deps import ApiRuntime, get_client_ip, is_cookie_secure, require_csrf
from api.schemas import (
    CreatePatientRequest,
    CreatePlanVersionRequest,
    LoginRequest,
)
from application.auth import (
    DOCTOR_BIND_KEY_PREFIX,
    AuthenticatedSession,
    AuthStorePort,
    DoctorTelegramBinder,
    create_telegram_bind_token,
    hash_password,
    hash_token,
    login,
    verify_password,
)
from application.maintenance import (
    SWEEP_BATCH_LIMIT,
    run_cleanup_and_retention,
    sweep_pending_work_once,
)
from application.onboarding import (
    consume_invite,
    create_invite_for_patient,
    create_patient_with_optional_plan,
    erase_patient_data_delete,
    record_consents,
    withdraw_consent_stop,
)
from application.onboarding.patient_history import list_patient_metrics
from application.outbox.service import deliver_outbox_item
from application.plans.queries import list_plan_versions
from application.ports import NullTaskDispatcher, OutboundMessage, TaskDispatcher, to_outbox_payload
from application.reminders.service import record_patient_action
from application.uow import UnitOfWorkFactory
from domain.errors import (
    ConflictError,
    DomainError,
    ForbiddenError,
    InvalidStateTransitionError,
    NotFoundError,
    RateLimitExceededError,
    UnauthorizedError,
    ValidationError,
)
from domain.ids import (
    ConsultationId,
    DoctorId,
    DoctorSessionId,
    LlmArtifactId,
    OccurrenceId,
    OutboxId,
    PatientId,
    ProtocolTemplateId,
)
from infrastructure.clock import MutableClock
from infrastructure.config import Settings
from infrastructure.db.models import (
    Doctor,
    DoctorSession,
    Invite,
    MetricDef,
    Outbox,
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ProtocolTemplate,
    ReminderOccurrence,
)
from infrastructure.logging import REDACTED_VALUE, configure_logging, scrub_sensitive_fields
from infrastructure.protocol_files import load_protocol_file
from infrastructure.storage import AttachmentStorage
from infrastructure.telegram import FakeChannelAdapter, TelegramChannelAdapter
from worker.broker import create_redis_broker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
API_ROUTERS_DIR = PROJECT_ROOT / "src" / "api" / "routers"
APPLICATION_DIR = PROJECT_ROOT / "src" / "application"
MAX_ROUTER_FUNCTION_LINES = 25

VALID_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


class InMemoryAuthStore:
    """Детерминированная имитация Redis для модульных тестов авторизации и rate-limit."""

    def __init__(self, clock: MutableClock) -> None:
        self._clock = clock
        self._counters: dict[str, tuple[int, datetime]] = {}
        self._ephemeral: dict[str, tuple[str, datetime]] = {}
        self.closed: bool = False

    async def ping(self) -> bool:
        return True

    async def increment_window(self, key: str, *, window_seconds: int) -> int:
        now = self._clock.now()
        entry = self._counters.get(key)
        if entry is None or entry[1] <= now:
            count = 1
            expires_at = now + timedelta(seconds=window_seconds)
        else:
            count = entry[0] + 1
            expires_at = entry[1]
        self._counters[key] = (count, expires_at)
        return count

    async def set_ephemeral(self, key: str, value: str, *, ttl_seconds: int) -> None:
        expires_at = self._clock.now() + timedelta(seconds=ttl_seconds)
        self._ephemeral[key] = (value, expires_at)

    async def pop_ephemeral(self, key: str) -> str | None:
        entry = self._ephemeral.pop(key, None)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at <= self._clock.now():
            return None
        return value

    async def aclose(self) -> None:
        self.closed = True

    def peek_ephemeral(self, key: str) -> tuple[str, datetime] | None:
        return self._ephemeral.get(key)


class FailingAuthStore:
    """Имитация недоступного Redis для проверки fail-closed поведения."""

    async def ping(self) -> bool:
        raise RuntimeError("redis down")

    async def increment_window(self, key: str, *, window_seconds: int) -> int:
        del key, window_seconds
        raise RuntimeError("redis down")

    async def set_ephemeral(self, key: str, value: str, *, ttl_seconds: int) -> None:
        del key, value, ttl_seconds
        raise RuntimeError("redis down")

    async def pop_ephemeral(self, key: str) -> str | None:
        del key
        raise RuntimeError("redis down")

    async def aclose(self) -> None:
        return None


class _FakeResult:
    def __init__(self, row: object) -> None:
        self._row = row

    def first(self) -> object:
        return self._row


class _QueuedSession:
    def __init__(
        self,
        *,
        execute_rows: list[object] | None = None,
        scalar_values: list[object] | None = None,
        raise_on_scalar: Exception | None = None,
        raise_on_flush: Exception | None = None,
    ) -> None:
        self._execute_rows = execute_rows if execute_rows is not None else []
        self._scalar_values = scalar_values if scalar_values is not None else []
        self._raise_on_scalar = raise_on_scalar
        self._raise_on_flush = raise_on_flush
        self.added: list[object] = []
        self.committed: bool = False

    async def execute(self, stmt: object) -> _FakeResult:
        del stmt
        row = self._execute_rows.pop(0) if self._execute_rows else None
        return _FakeResult(row)

    async def scalar(self, stmt: object) -> object:
        del stmt
        if self._raise_on_scalar is not None:
            raise self._raise_on_scalar
        return self._scalar_values.pop(0) if self._scalar_values else None

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.committed = True

    async def flush(self) -> None:
        if self._raise_on_flush is not None:
            raise self._raise_on_flush
        return None


class _FakeUoW:
    def __init__(self, session: _QueuedSession) -> None:
        self.session = session

    async def __aenter__(self) -> _FakeUoW:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, tb
        return None

    async def commit(self) -> None:
        await self.session.commit()

    async def flush(self) -> None:
        await self.session.flush()


class _FakeUoWFactory:
    def __init__(self, sessions: list[_QueuedSession]) -> None:
        self._sessions = sessions
        self._index = 0

    def __call__(self) -> _FakeUoW:
        idx = min(self._index, len(self._sessions) - 1)
        self._index += 1
        return _FakeUoW(self._sessions[idx])


def _make_uow_factory(sessions: list[_QueuedSession]) -> UnitOfWorkFactory:
    return cast(UnitOfWorkFactory, _FakeUoWFactory(sessions))


def _make_doctor(
    *,
    doc_id: UUID | None = None,
    email: str = "doctor@example.test",
    name: str = "Врач Карпов А.Н.",
    password_hash: str | None = None,
    is_active: bool = True,
    telegram_chat_id: int | None = None,
    llm_enabled: bool = False,
) -> Doctor:
    resolved_hash = password_hash if password_hash is not None else "$argon2id$stub"
    return Doctor(
        id=doc_id or uuid4(),
        name=name,
        email=email,
        password_hash=resolved_hash,
        telegram_chat_id=telegram_chat_id,
        llm_enabled=llm_enabled,
        is_active=is_active,
        created_at=datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
    )


def _make_session_row(
    doctor: Doctor,
    *,
    raw_token: str,
    csrf_token: str,
    now: datetime,
) -> tuple[DoctorSession, Doctor]:
    ds = DoctorSession(
        id=DoctorSessionId(uuid4()),
        doctor_id=doctor.id,
        token_hash=hash_token(raw_token),
        csrf_token=csrf_token,
        expires_at=now + timedelta(hours=24),
        revoked_at=None,
        created_at=now,
    )
    return ds, doctor


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_env="test",
        uploads_dir=tmp_path,
        session_cookie_name="adh_session",
        session_ttl_hours=24,
        session_cookie_secure=False,
        telegram_bot_username="adherence_test_bot",
    )


def _collect_imports(source: str, filename: str) -> list[tuple[int, str]]:
    tree = ast.parse(source, filename=filename)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            found.append((node.lineno, node.module))
            for alias in node.names:
                found.append((node.lineno, f"{node.module}.{alias.name}"))
    return found


def test_argon2id_hash_verify_and_password_bounds() -> None:
    pw_hash = hash_password("StrongPass123!")
    assert pw_hash.startswith("$argon2id$")
    assert verify_password(pw_hash, "StrongPass123!") is True
    assert verify_password(pw_hash, "WrongPass123!") is False
    assert verify_password("not-a-valid-argon2-hash", "StrongPass123!") is False

    with pytest.raises(ValidationError):
        hash_password("short77")
    with pytest.raises(ValidationError):
        hash_password("a" * 129)
    with pytest.raises(ValidationError):
        hash_password("        ")


async def test_login_rate_limit_window_reset_and_store_outage() -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    store: AuthStorePort = InMemoryAuthStore(clock)
    pw_hash = hash_password("CorrectPass123!")
    doc_id = uuid4()

    def _uow_for_attempt() -> UnitOfWorkFactory:
        return _make_uow_factory([_QueuedSession(execute_rows=[(doc_id, pw_hash, True)])])

    for _ in range(5):
        with pytest.raises(UnauthorizedError):
            await login(
                _uow_for_attempt(),
                clock,
                store,
                email="doc@example.test",
                password="WrongPassword1",
                client_ip="10.0.0.5",
            )

    with pytest.raises(RateLimitExceededError) as rl_exc:
        await login(
            _uow_for_attempt(),
            clock,
            store,
            email="doc@example.test",
            password="WrongPassword1",
            client_ip="10.0.0.5",
        )
    assert rl_exc.value.details["retry_after_seconds"] == 60

    clock.advance(timedelta(seconds=61))
    with pytest.raises(UnauthorizedError):
        await login(
            _uow_for_attempt(),
            clock,
            store,
            email="doc@example.test",
            password="WrongPassword1",
            client_ip="10.0.0.5",
        )

    with pytest.raises(DomainError) as outage_exc:
        await login(
            _uow_for_attempt(),
            clock,
            FailingAuthStore(),
            email="doc@example.test",
            password="WrongPassword1",
            client_ip="10.0.0.5",
        )
    assert outage_exc.value.code == "SERVICE_UNAVAILABLE"


async def test_doctor_telegram_binder_single_use_expiry_and_chat_id_guard() -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    store = InMemoryAuthStore(clock)
    doctor = _make_doctor(name="Беляева Наталья Игоревна")
    doc_id = DoctorId(doctor.id)

    create_uow = _make_uow_factory([_QueuedSession(scalar_values=[doctor.id])])
    issued = await create_telegram_bind_token(
        create_uow,
        clock,
        store,
        doctor_id=doc_id,
        bot_username="@adherence_bot",
        ttl_seconds=900,
    )
    expected_key = f"{DOCTOR_BIND_KEY_PREFIX}{hash_token(issued.raw_token)}"
    stored_entry = store.peek_ephemeral(expected_key)
    assert stored_entry is not None
    assert stored_entry[0] == str(doc_id)
    assert stored_entry[1] == clock.now() + timedelta(seconds=900)
    assert issued.bind_url == f"https://t.me/adherence_bot?start=doc_{issued.raw_token}"

    bind_session = _QueuedSession(scalar_values=[doctor, None])
    binder = DoctorTelegramBinder(_make_uow_factory([bind_session]), clock, store)

    bad_zero = await binder.bind_doctor_telegram(raw_token=issued.raw_token, telegram_chat_id=0)
    assert bad_zero.bound is False
    bad_group = await binder.bind_doctor_telegram(
        raw_token=issued.raw_token, telegram_chat_id=-100123
    )
    assert bad_group.bound is False

    ok = await binder.bind_doctor_telegram(raw_token=issued.raw_token, telegram_chat_id=555001)
    assert ok.bound is True
    assert ok.doctor_id == doc_id
    assert ok.doctor_name == "Беляева Наталья Игоревна"
    assert doctor.telegram_chat_id == 555001

    replay = await binder.bind_doctor_telegram(raw_token=issued.raw_token, telegram_chat_id=555001)
    assert replay.bound is False

    create_uow_2 = _make_uow_factory([_QueuedSession(scalar_values=[doctor.id])])
    issued_2 = await create_telegram_bind_token(
        create_uow_2,
        clock,
        store,
        doctor_id=doc_id,
        bot_username="adherence_bot",
        ttl_seconds=900,
    )
    clock.advance(timedelta(seconds=901))
    expired = await binder.bind_doctor_telegram(
        raw_token=issued_2.raw_token, telegram_chat_id=555002
    )
    assert expired.bound is False


async def test_bind_doctor_telegram_handles_integrity_error_race() -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    store = InMemoryAuthStore(clock)
    doctor = _make_doctor(name="Фролов Сергей Павлович")
    doc_id = DoctorId(doctor.id)

    issued = await create_telegram_bind_token(
        _make_uow_factory([_QueuedSession(scalar_values=[doctor.id]), _QueuedSession()]),
        clock,
        store,
        doctor_id=doc_id,
        bot_username="adherence_bot",
    )

    race_session = _QueuedSession(
        scalar_values=[doctor, None],
        raise_on_flush=IntegrityError("UPDATE doctor", {}, RuntimeError("duplicate chat_id")),
    )
    binder = DoctorTelegramBinder(_make_uow_factory([race_session]), clock, store)
    result = await binder.bind_doctor_telegram(
        raw_token=issued.raw_token,
        telegram_chat_id=555099,
    )
    assert result.bound is False
    assert result.doctor_id is None
    assert race_session.committed is False
    assert race_session.added == []


async def test_create_telegram_bind_token_skips_audit_on_store_failure() -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    doctor = _make_doctor(name="Егорова Марина Викторовна")
    read_session = _QueuedSession(scalar_values=[doctor.id])
    write_session = _QueuedSession()

    with pytest.raises(DomainError) as exc_info:
        await create_telegram_bind_token(
            _make_uow_factory([read_session, write_session]),
            clock,
            FailingAuthStore(),
            doctor_id=DoctorId(doctor.id),
            bot_username="adherence_bot",
        )
    assert exc_info.value.code == "SERVICE_UNAVAILABLE"
    assert read_session.committed is False
    assert read_session.added == []
    assert write_session.committed is False
    assert write_session.added == []


def test_is_cookie_secure_policy(tmp_path: Path) -> None:
    assert (
        is_cookie_secure(Settings(app_env="dev", session_cookie_secure=False, uploads_dir=tmp_path))
        is False
    )
    assert (
        is_cookie_secure(Settings(app_env="dev", session_cookie_secure=True, uploads_dir=tmp_path))
        is True
    )
    assert (
        is_cookie_secure(
            Settings(app_env="demo", session_cookie_secure=False, uploads_dir=tmp_path)
        )
        is False
    )
    assert (
        is_cookie_secure(Settings(app_env="demo", session_cookie_secure=True, uploads_dir=tmp_path))
        is True
    )
    assert (
        is_cookie_secure(
            Settings(app_env="prod", session_cookie_secure=False, uploads_dir=tmp_path)
        )
        is True
    )
    assert (
        is_cookie_secure(
            Settings(app_env="test", session_cookie_secure=False, uploads_dir=tmp_path)
        )
        is False
    )
    assert (
        is_cookie_secure(Settings(app_env="test", session_cookie_secure=True, uploads_dir=tmp_path))
        is True
    )


def _fake_request(
    *,
    peer_host: str | None,
    x_real_ip: str | None = None,
    runtime: ApiRuntime | None = None,
) -> Request:
    headers = {"X-Real-IP": x_real_ip} if x_real_ip is not None else {}
    client = SimpleNamespace(host=peer_host) if peer_host is not None else None
    app = SimpleNamespace(state=SimpleNamespace(runtime=runtime))
    return cast(Request, SimpleNamespace(client=client, headers=headers, app=app))


def test_get_client_ip_trusted_proxy_and_fail_closed(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    settings = _test_settings(tmp_path)
    runtime = ApiRuntime(
        settings=settings,
        uow_factory=_make_uow_factory([]),
        clock=clock,
        auth_store=InMemoryAuthStore(clock),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )

    assert (
        get_client_ip(
            _fake_request(peer_host="127.0.0.1", x_real_ip="198.51.100.42", runtime=runtime)
        )
        == "198.51.100.42"
    )
    assert (
        get_client_ip(
            _fake_request(peer_host="172.18.0.5", x_real_ip="2001:db8::10"),
            settings,
        )
        == "2001:db8::10"
    )
    assert (
        get_client_ip(
            _fake_request(peer_host="203.0.113.5", x_real_ip="198.51.100.42"),
            settings,
        )
        == "203.0.113.5"
    )
    assert (
        get_client_ip(
            _fake_request(peer_host="127.0.0.1", x_real_ip="bad;ip"),
            settings,
        )
        == "127.0.0.1"
    )
    assert (
        get_client_ip(
            _fake_request(peer_host="127.0.0.1", x_real_ip="198.51.100.1, 198.51.100.2"),
            settings,
        )
        == "127.0.0.1"
    )
    no_proxy_settings = Settings(
        app_env="test",
        uploads_dir=tmp_path,
        trusted_proxy_ips="",
    )
    assert (
        get_client_ip(
            _fake_request(peer_host="127.0.0.1", x_real_ip="198.51.100.42"),
            no_proxy_settings,
        )
        == "127.0.0.1"
    )
    bad_cidr_settings = Settings(
        app_env="test",
        uploads_dir=tmp_path,
        trusted_proxy_ips="not-a-cidr, 127.0.0.1",
    )
    assert (
        get_client_ip(
            _fake_request(peer_host="127.0.0.1", x_real_ip="198.51.100.77"),
            bad_cidr_settings,
        )
        == "198.51.100.77"
    )
    assert (
        get_client_ip(_fake_request(peer_host=None, x_real_ip="198.51.100.42"), settings)
        == "unknown"
    )


async def test_health_live_security_headers_and_request_id(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    app = create_app(
        settings=_test_settings(tmp_path),
        uow_factory=_make_uow_factory([_QueuedSession(scalar_values=[1])]),
        clock=clock,
        auth_store=InMemoryAuthStore(clock),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        ok_resp = await client.get("/api/v1/health/live", headers={"X-Request-ID": "req-123"})
        assert ok_resp.status_code == 200
        assert ok_resp.json() == {"status": "ok"}
        assert ok_resp.headers["X-Request-ID"] == "req-123"
        assert ok_resp.headers["X-Content-Type-Options"] == "nosniff"
        assert ok_resp.headers["X-Frame-Options"] == "DENY"
        assert ok_resp.headers["Referrer-Policy"] == "no-referrer"

        bad_id_resp = await client.get(
            "/api/v1/health/live", headers={"X-Request-ID": "bad id! @#$"}
        )
        assert bad_id_resp.status_code == 200
        generated_id = bad_id_resp.headers["X-Request-ID"]
        assert generated_id != "bad id! @#$"
        assert len(generated_id) == 32


async def test_health_ready_ok_and_degraded_branches(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    settings = _test_settings(tmp_path)

    app_ok = create_app(
        settings=settings,
        uow_factory=_make_uow_factory([_QueuedSession(scalar_values=[1])]),
        clock=clock,
        auth_store=InMemoryAuthStore(clock),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_ok), base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/v1/health/ready")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "db": True, "redis": True}

    app_redis_down = create_app(
        settings=settings,
        uow_factory=_make_uow_factory([_QueuedSession(scalar_values=[1])]),
        clock=clock,
        auth_store=FailingAuthStore(),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_redis_down), base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/v1/health/ready")
        assert resp.status_code == 503
        assert resp.json() == {"status": "degraded", "db": True, "redis": False}

    app_db_down = create_app(
        settings=settings,
        uow_factory=_make_uow_factory(
            [_QueuedSession(raise_on_scalar=RuntimeError("db unreachable"))]
        ),
        clock=clock,
        auth_store=InMemoryAuthStore(clock),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_db_down), base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/v1/health/ready")
        assert resp.status_code == 503
        assert resp.json() == {"status": "degraded", "db": False, "redis": True}


async def test_domain_error_mapping_and_422_strips_password_input(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    probe_router = APIRouter(prefix="/_probe")

    @dataclass(frozen=True)
    class _Case:
        path: str
        exc: DomainError
        expected_status: int
        expected_code: str

    cases: list[_Case] = [
        _Case("401", UnauthorizedError("Auth needed."), 401, "UNAUTHORIZED"),
        _Case("403", ForbiddenError("Denied."), 403, "FORBIDDEN"),
        _Case(
            "404",
            NotFoundError(
                "Missing.",
                details={
                    "storage_key": "attachments/secret-key.jpg",
                    "path": "/var/uploads/secret-key.jpg",
                    "resource": "attachment",
                },
            ),
            404,
            "NOT_FOUND",
        ),
        _Case("409c", ConflictError("Duplicate."), 409, "CONFLICT"),
        _Case("409s", InvalidStateTransitionError("Bad state."), 409, "INVALID_STATE_TRANSITION"),
        _Case("422", ValidationError("Bad input."), 422, "VALIDATION_ERROR"),
        _Case(
            "429",
            RateLimitExceededError("Slow down.", details={"retry_after_seconds": 60}),
            429,
            "RATE_LIMIT_EXCEEDED",
        ),
        _Case("503", DomainError("Down.", code="SERVICE_UNAVAILABLE"), 503, "SERVICE_UNAVAILABLE"),
    ]
    exc_by_path = {c.path: c.exc for c in cases}

    @probe_router.get("/{kind}")
    async def _raise_domain(kind: str) -> dict[str, str]:
        raise exc_by_path[kind]

    app = create_app(
        settings=_test_settings(tmp_path),
        uow_factory=_make_uow_factory([_QueuedSession()]),
        clock=clock,
        auth_store=InMemoryAuthStore(clock),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
        extra_routers=(probe_router,),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        for case in cases:
            resp = await client.get(f"/api/v1/_probe/{case.path}")
            assert resp.status_code == case.expected_status
            body = resp.json()
            assert body["error"]["code"] == case.expected_code
            assert isinstance(body["error"]["message"], str)
            assert isinstance(body["error"]["details"], dict)
            if case.expected_status == 429:
                assert resp.headers["Retry-After"] == "60"
            if case.path == "404":
                assert "storage_key" not in body["error"]["details"]
                assert "path" not in body["error"]["details"]
                assert body["error"]["details"] == {"resource": "attachment"}
                assert "secret-key.jpg" not in resp.text

        secret_pw = "UltraSecretPassword999!"
        val_resp = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "doc@example.test",
                "password": secret_pw,
                "unexpected_extra": "boom",
            },
        )
        assert val_resp.status_code == 422
        assert val_resp.json()["error"]["code"] == "VALIDATION_ERROR"
        assert secret_pw not in val_resp.text


async def test_unhandled_error_logs_correlation_id_matching_request_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    probe_router = APIRouter(prefix="/_boom")

    @probe_router.get("/crash")
    async def _crash() -> dict[str, str]:
        raise RuntimeError("unexpected failure")

    recorded: list[tuple[str, dict[str, object]]] = []

    def _capture_error(event: str, **kwargs: object) -> None:
        recorded.append((event, kwargs))

    monkeypatch.setattr(api_app.logger, "error", _capture_error)

    app = create_app(
        settings=_test_settings(tmp_path),
        uow_factory=_make_uow_factory([_QueuedSession()]),
        clock=clock,
        auth_store=InMemoryAuthStore(clock),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
        extra_routers=(probe_router,),
    )

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        explicit_resp = await client.get(
            "/api/v1/_boom/crash", headers={"X-Request-ID": "err-corr-42"}
        )
        assert explicit_resp.status_code == 500
        assert explicit_resp.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert explicit_resp.headers["X-Request-ID"] == "err-corr-42"
        assert recorded[-1] == (
            "api_unhandled_error",
            {"error_type": "RuntimeError", "correlation_id": "err-corr-42"},
        )

        generated_resp = await client.get("/api/v1/_boom/crash")
        assert generated_resp.status_code == 500
        gen_id = generated_resp.headers["X-Request-ID"]
        assert len(gen_id) == 32
        assert recorded[-1] == (
            "api_unhandled_error",
            {"error_type": "RuntimeError", "correlation_id": gen_id},
        )


async def test_require_csrf_enforces_constant_time_header_match(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    doctor = _make_doctor()
    raw_session = "session-token-for-csrf-test"
    csrf_token = "a" * 64
    session_row = _make_session_row(
        doctor, raw_token=raw_session, csrf_token=csrf_token, now=clock.now()
    )

    probe_router = APIRouter(prefix="/_csrf")

    @probe_router.post("/check")
    async def _check_csrf(
        session: Annotated[AuthenticatedSession, Depends(require_csrf)],
    ) -> dict[str, str]:
        return {"doctor_id": str(session.doctor.id)}

    sessions = [
        _QueuedSession(execute_rows=[session_row]),
        _QueuedSession(execute_rows=[session_row]),
        _QueuedSession(execute_rows=[session_row]),
    ]
    app = create_app(
        settings=_test_settings(tmp_path),
        uow_factory=_make_uow_factory(sessions),
        clock=clock,
        auth_store=InMemoryAuthStore(clock),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
        extra_routers=(probe_router,),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        cookies={"adh_session": raw_session},
    ) as client:
        missing = await client.post("/api/v1/_csrf/check")
        assert missing.status_code == 403
        assert missing.json()["error"]["code"] == "CSRF_INVALID"

        wrong = await client.post("/api/v1/_csrf/check", headers={"X-CSRF-Token": "b" * 64})
        assert wrong.status_code == 403
        assert wrong.json()["error"]["code"] == "CSRF_INVALID"

        ok = await client.post("/api/v1/_csrf/check", headers={"X-CSRF-Token": csrf_token})
        assert ok.status_code == 200
        assert ok.json() == {"doctor_id": str(doctor.id)}


async def test_attachment_download_owner_headers_and_foreign_404(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    stored = storage.save(VALID_JPEG, "image/jpeg")

    doctor = _make_doctor()
    raw_session = "session-token-attachment-test"
    session_row = _make_session_row(
        doctor, raw_token=raw_session, csrf_token="c" * 64, now=clock.now()
    )

    cons_id = uuid4()
    att_id = uuid4()
    sessions = [
        _QueuedSession(execute_rows=[session_row]),
        _QueuedSession(execute_rows=[(stored.storage_key, stored.mime_type)]),
        _QueuedSession(execute_rows=[session_row]),
        _QueuedSession(execute_rows=[None]),
    ]
    app = create_app(
        settings=_test_settings(tmp_path),
        uow_factory=_make_uow_factory(sessions),
        clock=clock,
        auth_store=InMemoryAuthStore(clock),
        storage=storage,
        dispatcher=NullTaskDispatcher(),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        cookies={"adh_session": raw_session},
    ) as client:
        ok_resp = await client.get(f"/api/v1/consultations/{cons_id}/attachments/{att_id}")
        assert ok_resp.status_code == 200
        assert ok_resp.headers["content-type"].startswith("image/jpeg")
        assert ok_resp.headers["Content-Disposition"] == "inline"
        assert ok_resp.headers["X-Content-Type-Options"] == "nosniff"
        assert ok_resp.headers["Cache-Control"] == "private, no-store"
        assert ok_resp.content == VALID_JPEG

        foreign_resp = await client.get(f"/api/v1/consultations/{cons_id}/attachments/{att_id}")
        assert foreign_resp.status_code == 404
        assert foreign_resp.json()["error"]["code"] == "NOT_FOUND"


def test_strict_schemas_forbid_extra_red_flag_guard_and_all_exports() -> None:
    with pytest.raises(PydanticValidationError):
        LoginRequest.model_validate({"email": "a@b.test", "password": "secret", "extra": 1})

    with pytest.raises(PydanticValidationError):
        CreatePatientRequest.model_validate(
            {"display_name": "Иван", "timezone": "Europe/Moscow", "unknown_field": True}
        )

    valid_item = {
        "kind": "medication",
        "title": "Приём препарата",
        "instructions": "После еды",
        "schedule": {"times": ["09:00"]},
        "window_minutes": 60,
        "remind_policy": {
            "repeat_count": 2,
            "repeat_every_min": 15,
            "max_snoozes": 1,
            "snooze_minutes": 15,
        },
        "escalation_policy": {
            "consecutive_misses": 3,
            "rate_threshold": 0.7,
            "rate_window_days": 7,
        },
    }
    validated_plan = CreatePlanVersionRequest.model_validate({"items": [valid_item]})
    assert len(validated_plan.items) == 1

    with pytest.raises(PydanticValidationError) as extra_exc:
        CreatePlanVersionRequest.model_validate({"items": [valid_item], "extra_key": "nope"})
    assert "extra_forbidden" in str(extra_exc.value)

    with pytest.raises(PydanticValidationError) as rf_exc:
        CreatePlanVersionRequest.model_validate(
            {
                "items": [valid_item],
                "triage_rules": [
                    {
                        "code": "rf_invalid_watch",
                        "priority": 1,
                        "is_red_flag": True,
                        "level": "watch",
                        "message_key": "urgent_default",
                        "when": {"source": "answer", "key": "pain", "op": ">=", "value": 8},
                    }
                ],
            }
        )
    assert "urgent" in str(rf_exc.value).lower()

    required_dtos = {
        "HealthLiveResponse",
        "HealthReadyResponse",
        "LoginRequest",
        "LoginResponse",
        "MeResponse",
        "DoctorSettingsUpdateRequest",
        "DoctorSettingsResponse",
        "TelegramBindTokenResponse",
        "ProtocolTemplateListResponse",
        "ProtocolTemplateDetail",
        "PatientListResponse",
        "CreatePatientRequest",
        "CreatePatientResponse",
        "PatientDetailResponse",
        "InviteResponse",
        "CreatePlanVersionRequest",
        "CreatePlanVersionResponse",
        "PlanVersionListResponse",
        "PlanPauseRequest",
        "PlanPauseResponse",
        "TriageListResponse",
        "PatientMetricsResponse",
        "ConsultationListResponse",
        "ConsultationDetailResponse",
        "CreateConsultationMessageRequest",
        "CreateConsultationMessageResponse",
        "CloseConsultationRequest",
        "CloseConsultationResponse",
        "EscalationListResponse",
        "EscalationActionResponse",
        "MetricsOverviewResponse",
        "LlmArtifactQueuedResponse",
        "LlmArtifactResponse",
    }
    exported = set(api_schemas.__all__)
    assert required_dtos <= exported
    for name in required_dtos:
        assert hasattr(api_schemas, name)


def test_api_routers_ast_max_25_lines_and_layer_import_boundaries() -> None:
    router_files = sorted(API_ROUTERS_DIR.glob("*.py"))
    assert len(router_files) >= 5

    line_violations: list[str] = []
    router_import_violations: list[str] = []
    for path in router_files:
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno is not None
                line_count = node.end_lineno - node.lineno + 1
                if line_count > MAX_ROUTER_FUNCTION_LINES:
                    line_violations.append(
                        f"{rel}:{node.lineno} {node.name} has {line_count} lines "
                        f"(max {MAX_ROUTER_FUNCTION_LINES})"
                    )
        for lineno, mod in _collect_imports(source, rel):
            top = mod.split(".", 1)[0]
            if (
                top == "sqlalchemy"
                or mod == "infrastructure.db"
                or mod.startswith("infrastructure.db.")
            ):
                router_import_violations.append(f"{rel}:{lineno}: forbidden import '{mod}'")

    assert line_violations == [], "\n".join(line_violations)
    assert router_import_violations == [], "\n".join(router_import_violations)

    app_violations: list[str] = []
    for path in sorted(APPLICATION_DIR.rglob("*.py")):
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        for lineno, mod in _collect_imports(source, rel):
            top = mod.split(".", 1)[0]
            if top in {"api", "fastapi", "bot", "worker", "aiogram"}:
                app_violations.append(f"{rel}:{lineno}: forbidden import '{mod}'")
    assert app_violations == [], "\n".join(app_violations)


class _AtomicTxScalars:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return list(self._rows)


class _AtomicTxSession:
    def __init__(
        self,
        *,
        doctor: Doctor,
        template: ProtocolTemplate,
        fail_on_plan_version_flush: bool = False,
    ) -> None:
        self._doctor = doctor
        self._template = template
        self._fail_on_plan_version_flush = fail_on_plan_version_flush
        self.patient: Patient | None = None
        self.plan: Plan | None = None
        self.plan_version: PlanVersion | None = None
        self.added: list[object] = []
        self.commits: int = 0
        self.rollbacks: int = 0

    async def get(self, model: object, ident: object) -> object:
        if model is Doctor and ident == self._doctor.id:
            return self._doctor
        return None

    async def scalar(self, stmt: object) -> object:
        if not isinstance(stmt, Select):
            return None
        sql = str(stmt)
        if "FROM protocol_template" in sql:
            if "protocol_template.id" in sql and "protocol_template.slug" not in sql:
                return self._template.id
            return self._template
        if "FROM patient" in sql:
            return self.patient
        if "FROM plan_version" in sql:
            return self.plan_version.number if self.plan_version is not None else None
        if "FROM plan" in sql:
            return self.plan
        return None

    async def scalars(self, stmt: object) -> _AtomicTxScalars:
        if isinstance(stmt, Update):
            return _AtomicTxScalars([])
        return _AtomicTxScalars([])

    def add(self, obj: object) -> None:
        self.added.append(obj)
        if isinstance(obj, Patient):
            self.patient = obj
        elif isinstance(obj, Plan):
            self.plan = obj
        elif isinstance(obj, PlanVersion):
            self.plan_version = obj

    async def flush(self) -> None:
        if self._fail_on_plan_version_flush and self.plan_version is not None:
            raise RuntimeError("simulated plan failure")

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class _AtomicTxUoW:
    def __init__(self, session: _AtomicTxSession, tracker: dict[str, int]) -> None:
        self.session = session
        self._tracker = tracker

    async def __aenter__(self) -> _AtomicTxUoW:
        self._tracker["entries"] += 1
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc, tb
        if exc_type is not None:
            await self.session.rollback()

    async def flush(self) -> None:
        await self.session.flush()

    async def commit(self) -> None:
        await self.session.commit()


class _RecordingDispatcher(NullTaskDispatcher):
    def __init__(self, session: _AtomicTxSession) -> None:
        self._session = session
        self.calls: list[tuple[str, int]] = []

    async def enqueue_materialize_reminders(self) -> None:
        self.calls.append(("materialize_reminders", self._session.commits))

    async def enqueue_deliver_outbox(self, outbox_id: OutboxId) -> None:
        del outbox_id
        self.calls.append(("deliver_outbox", self._session.commits))

    async def enqueue_send_reminder(self, occurrence_id: OccurrenceId) -> None:
        del occurrence_id

    async def enqueue_close_window(self, occurrence_id: OccurrenceId) -> None:
        del occurrence_id

    async def enqueue_check_consultation_sla(self, consultation_id: ConsultationId) -> None:
        del consultation_id

    async def enqueue_llm_artifact(self, artifact_id: LlmArtifactId) -> None:
        del artifact_id


async def test_create_patient_with_optional_plan_single_tx_and_rollback() -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    doctor = _make_doctor()
    spec = load_protocol_file(PROJECT_ROOT / "protocols" / "post_op_recovery.yaml")
    tpl_id = ProtocolTemplateId(uuid4())
    template = ProtocolTemplate(
        id=tpl_id,
        doctor_id=None,
        slug=spec.slug,
        title=spec.title,
        specialty=spec.specialty,
        version=spec.version,
        body=spec.model_dump(mode="json", by_alias=True),
        is_system=True,
        is_illustrative=spec.is_illustrative,
        created_at=clock.now(),
    )

    ok_session = _AtomicTxSession(doctor=doctor, template=template)
    ok_tracker = {"entries": 0}
    ok_uow_factory = cast(UnitOfWorkFactory, lambda: _AtomicTxUoW(ok_session, ok_tracker))
    ok_dispatcher = _RecordingDispatcher(ok_session)

    res = await create_patient_with_optional_plan(
        ok_uow_factory,
        clock,
        doctor_id=DoctorId(doctor.id),
        display_name="Захарова Оксана Дмитриевна",
        template_id=tpl_id,
        dispatcher=cast(TaskDispatcher, ok_dispatcher),
    )

    assert ok_tracker["entries"] == 1
    assert ok_session.commits == 1
    assert ok_session.rollbacks == 0
    assert res.plan is not None
    assert res.plan.current_version_number == 1
    assert ok_dispatcher.calls == [("materialize_reminders", 1)]

    fail_session = _AtomicTxSession(
        doctor=doctor,
        template=template,
        fail_on_plan_version_flush=True,
    )
    fail_tracker = {"entries": 0}
    fail_uow_factory = cast(UnitOfWorkFactory, lambda: _AtomicTxUoW(fail_session, fail_tracker))
    fail_dispatcher = _RecordingDispatcher(fail_session)

    with pytest.raises(RuntimeError, match="simulated plan failure"):
        await create_patient_with_optional_plan(
            fail_uow_factory,
            clock,
            doctor_id=DoctorId(doctor.id),
            display_name="Захарова Оксана Дмитриевна",
            template_id=tpl_id,
            dispatcher=cast(TaskDispatcher, fail_dispatcher),
        )

    assert fail_tracker["entries"] == 1
    assert fail_session.commits == 0
    assert fail_session.rollbacks == 1
    assert fail_dispatcher.calls == []


async def test_login_per_ip_rate_limit_blocks_email_spraying() -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    store: AuthStorePort = InMemoryAuthStore(clock)

    def _empty_uow() -> UnitOfWorkFactory:
        return _make_uow_factory([_QueuedSession(execute_rows=[None])])

    for idx in range(20):
        with pytest.raises(UnauthorizedError):
            await login(
                _empty_uow(),
                clock,
                store,
                email=f"user{idx}@example.test",
                password="WrongPassword1",
                client_ip="10.0.0.99",
            )

    with pytest.raises(RateLimitExceededError) as rl_exc:
        await login(
            _empty_uow(),
            clock,
            store,
            email="user999@example.test",
            password="WrongPassword1",
            client_ip="10.0.0.99",
        )
    assert rl_exc.value.details["retry_after_seconds"] == 60


async def test_consume_invite_locks_patient_before_invite_and_rechecks_used_at() -> None:

    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    pat_id = uuid4()
    inv_id = uuid4()
    patient = Patient(
        id=pat_id,
        pseudo_id=uuid4(),
        doctor_id=uuid4(),
        display_name="Романов Денис Сергеевич",
        timezone="Europe/Moscow",
        status="invited",
        show_medication_names=False,
        created_at=clock.now(),
    )
    used_invite = Invite(
        id=inv_id,
        patient_id=pat_id,
        token_hash=hash_token("one-time-token"),
        expires_at=clock.now() + timedelta(hours=24),
        used_at=clock.now() - timedelta(seconds=5),
        created_at=clock.now() - timedelta(minutes=1),
    )

    seen_stmts: list[str] = []

    class _LockOrderSession:
        def __init__(self, responses: list[object]) -> None:
            self._responses = responses

        async def scalar(self, stmt: object) -> object:
            seen_stmts.append(str(stmt))
            return self._responses.pop(0)

    class _LockOrderUoW:
        def __init__(self, session: _LockOrderSession) -> None:
            self.session = session

        async def __aenter__(self) -> _LockOrderUoW:
            return self

        async def __aexit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            del exc_type, exc, tb

        async def commit(self) -> None:
            raise AssertionError("commit must not be called for already-used invite")

        async def rollback(self) -> None:
            return None

    sess = _LockOrderSession([pat_id, patient, used_invite])
    uow_factory = cast(UnitOfWorkFactory, lambda: _LockOrderUoW(sess))

    with pytest.raises(NotFoundError):
        await consume_invite(
            uow_factory,
            clock,
            raw_token="one-time-token",
            telegram_user_id=777001,
        )

    assert len(seen_stmts) == 3
    assert "FOR UPDATE" not in seen_stmts[0].upper()
    assert "FROM patient" in seen_stmts[1] and "FOR UPDATE" in seen_stmts[1].upper()
    assert "FROM invite" in seen_stmts[2] and "FOR UPDATE" in seen_stmts[2].upper()


async def test_def048_create_patient_plan_uses_russian_template_title() -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    doctor = _make_doctor()
    spec = load_protocol_file(PROJECT_ROOT / "protocols" / "post_op_recovery.yaml")
    tpl_id = ProtocolTemplateId(uuid4())
    template = ProtocolTemplate(
        id=tpl_id,
        doctor_id=None,
        slug=spec.slug,
        title=spec.title,
        specialty=spec.specialty,
        version=spec.version,
        body=spec.model_dump(mode="json", by_alias=True),
        is_system=True,
        is_illustrative=spec.is_illustrative,
        created_at=clock.now(),
    )
    sess = _AtomicTxSession(doctor=doctor, template=template)
    tracker = {"entries": 0}
    uow_factory = cast(UnitOfWorkFactory, lambda: _AtomicTxUoW(sess, tracker))

    await create_patient_with_optional_plan(
        uow_factory,
        clock,
        doctor_id=DoctorId(doctor.id),
        display_name="Петрова Анна Игоревна",
        template_id=tpl_id,
    )
    assert sess.plan_version is not None
    assert sess.plan_version.change_note == f"Создан из шаблона «{spec.title}» (v{spec.version})"


async def test_def010_def013_erase_clears_change_note_doctor_outbox_and_hides_versions() -> None:

    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    pat_id = PatientId(uuid4())
    doc_id = DoctorId(uuid4())
    cons_id = uuid4()
    esc_id = uuid4()
    patient = Patient(
        id=pat_id,
        pseudo_id=uuid4(),
        doctor_id=doc_id,
        display_name="Иванов Иван",
        telegram_user_id=123456,
        timezone="Europe/Moscow",
        status="active",
        show_medication_names=False,
        created_at=clock.now(),
    )

    executed_sql: list[str] = []
    scalar_batches: list[list[object]] = [
        [uuid4()],  # occ_ids
        [uuid4()],  # patient box_ids
        [cons_id],  # cons_ids
        [esc_id],  # esc_ids
        [uuid4()],  # doc_box_ids
        [],  # storage_keys
    ]

    class _DeleteSession:
        def __init__(self) -> None:
            self.added: list[object] = []
            self.committed = False

        async def scalar(self, stmt: object) -> object:
            executed_sql.append(str(stmt))
            return patient

        async def scalars(self, stmt: object) -> _AtomicTxScalars:
            executed_sql.append(str(stmt))
            return _AtomicTxScalars(scalar_batches.pop(0) if scalar_batches else [])

        async def execute(self, stmt: object) -> None:
            executed_sql.append(str(stmt))

        def add(self, obj: object) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            self.committed = True

    class _DeleteUoW:
        def __init__(self, session: _DeleteSession) -> None:
            self.session = session

        async def __aenter__(self) -> _DeleteUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def commit(self) -> None:
            await self.session.commit()

    del_sess = _DeleteSession()
    res = await erase_patient_data_delete(
        cast(UnitOfWorkFactory, lambda: _DeleteUoW(del_sess)),
        clock,
        patient_id=pat_id,
    )
    assert del_sess.committed is True
    assert res.cancelled_outbox == 2
    assert any("UPDATE plan_version SET change_note=" in sql for sql in executed_sql)
    assert any(
        "UPDATE outbox" in sql and "outbox.recipient_type =" in sql and "outbox.dedup_key IN" in sql
        for sql in executed_sql
    )

    # list_plan_versions hides versions for deleted patient (deleted_at is not None)
    deleted_patient = Patient(
        id=pat_id,
        pseudo_id=uuid4(),
        doctor_id=doc_id,
        display_name="Удалённый пациент",
        timezone="Europe/Moscow",
        status="withdrawn",
        deleted_at=clock.now(),
        show_medication_names=False,
        created_at=clock.now(),
    )
    ver_uow = _make_uow_factory([_QueuedSession(scalar_values=[deleted_patient])])
    versions = await list_plan_versions(ver_uow, doctor_id=doc_id, patient_id=pat_id)
    assert versions == ()


async def test_def027_stop_clears_tg_id_and_allows_reinvite_for_non_deleted() -> None:

    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    doc_id = DoctorId(uuid4())
    pat_id = PatientId(uuid4())
    patient = Patient(
        id=pat_id,
        pseudo_id=uuid4(),
        doctor_id=doc_id,
        display_name="Сидоров Пётр",
        telegram_user_id=777999,
        timezone="Europe/Moscow",
        status="active",
        show_medication_names=False,
        created_at=clock.now(),
    )

    class _LifecycleSession:
        def __init__(
            self,
            *,
            scalar_values: list[object] | None = None,
            scalars_batches: list[list[object]] | None = None,
        ) -> None:
            self._scalar_values = list(scalar_values or [])
            self._scalars_batches = list(scalars_batches or [])
            self.added: list[object] = []
            self.executed: list[object] = []
            self.committed = False

        async def scalar(self, stmt: object) -> object:
            del stmt
            return self._scalar_values.pop(0) if self._scalar_values else None

        async def scalars(self, stmt: object) -> _AtomicTxScalars:
            del stmt
            return _AtomicTxScalars(self._scalars_batches.pop(0) if self._scalars_batches else [])

        async def execute(self, stmt: object) -> None:
            self.executed.append(stmt)

        def add(self, obj: object) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            self.committed = True

        async def rollback(self) -> None:
            return None

    class _LifecycleUoW:
        def __init__(self, session: _LifecycleSession) -> None:
            self.session = session

        async def __aenter__(self) -> _LifecycleUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def commit(self) -> None:
            await self.session.commit()

        async def rollback(self) -> None:
            await self.session.rollback()

    # 1. /stop clears telegram_user_id and sets status='withdrawn'
    stop_sess = _LifecycleSession(scalar_values=[patient], scalars_batches=[[], []])
    await withdraw_consent_stop(
        cast(UnitOfWorkFactory, lambda: _LifecycleUoW(stop_sess)),
        clock,
        patient_id=pat_id,
    )
    assert patient.status == "withdrawn"
    tg_after_stop: int | None = patient.telegram_user_id
    assert tg_after_stop is None

    # 2. Re-issuing invite transitions withdrawn (deleted_at is None) -> invited
    inv_sess = _LifecycleSession(scalar_values=[patient])
    inv_res = await create_invite_for_patient(
        cast(UnitOfWorkFactory, lambda: _LifecycleUoW(inv_sess)),
        clock,
        doctor_id=doc_id,
        patient_id=pat_id,
    )
    assert patient.status == "invited"
    invite_obj = next(obj for obj in inv_sess.added if isinstance(obj, Invite))

    # 3. Consuming invite binds telegram_user_id again (even if status were withdrawn)
    patient.status = "withdrawn"
    cons_sess = _LifecycleSession(scalar_values=[pat_id, patient, invite_obj, None])
    consume_res = await consume_invite(
        cast(UnitOfWorkFactory, lambda: _LifecycleUoW(cons_sess)),
        clock,
        raw_token=inv_res.raw_token,
        telegram_user_id=777999,
    )
    assert consume_res.status == "invited"
    tg_after_rebind: int | None = patient.telegram_user_id
    assert tg_after_rebind == 777999

    # 4. Recording consents transitions invited -> active
    consent_sess = _LifecycleSession(scalar_values=[patient], scalars_batches=[[]])
    rec_res = await record_consents(
        cast(UnitOfWorkFactory, lambda: _LifecycleUoW(consent_sess)),
        clock,
        patient_id=pat_id,
        reminders_accepted=True,
        doctor_sharing_accepted=True,
    )
    assert rec_res.status == "active"
    assert patient.status == "active"
    assert any(
        isinstance(stmt, Update) and stmt.table.name == "plan" for stmt in consent_sess.executed
    )

    # 5. Deleted patient (deleted_at is not None) is rejected by all three
    patient.status = "withdrawn"
    patient.deleted_at = clock.now()
    with pytest.raises(InvalidStateTransitionError):
        await create_invite_for_patient(
            cast(
                UnitOfWorkFactory,
                lambda: _LifecycleUoW(_LifecycleSession(scalar_values=[patient])),
            ),
            clock,
            doctor_id=doc_id,
            patient_id=pat_id,
        )
    with pytest.raises(InvalidStateTransitionError):
        await consume_invite(
            cast(
                UnitOfWorkFactory,
                lambda: _LifecycleUoW(_LifecycleSession(scalar_values=[pat_id, patient])),
            ),
            clock,
            raw_token=inv_res.raw_token,
            telegram_user_id=777999,
        )
    with pytest.raises(InvalidStateTransitionError):
        await record_consents(
            cast(
                UnitOfWorkFactory,
                lambda: _LifecycleUoW(_LifecycleSession(scalar_values=[patient])),
            ),
            clock,
            patient_id=pat_id,
            reminders_accepted=True,
            doctor_sharing_accepted=True,
        )


def test_def012_logging_scrubs_telegram_tokens_auth_headers_and_tracebacks() -> None:

    scrubbed = scrub_sensitive_fields(
        None,
        "error",
        {
            "event": "http_fail",
            "url": "https://api.telegram.org/bot123456:ABC-DEF_999/sendMessage",
            "header_dump": "Authorization: Bearer eyJhbGciOi.secret.tok",
            "ya_dump": "Authorization: Api-Key AQVN_secret_key_42",
            "exception": (
                "Traceback:\n"
                "RuntimeError: https://api.telegram.org/bot987654:XYZ_tok/getMe "
                "Bearer super_secret_jwt Api-Key yandex_secret_key"
            ),
        },
    )
    assert "123456:ABC-DEF_999" not in str(scrubbed["url"])
    assert f"/bot{REDACTED_VALUE}/sendMessage" in str(scrubbed["url"])
    assert "eyJhbGciOi.secret.tok" not in str(scrubbed["header_dump"])
    assert f"Bearer {REDACTED_VALUE}" in str(scrubbed["header_dump"])
    assert "AQVN_secret_key_42" not in str(scrubbed["ya_dump"])
    assert f"Api-Key {REDACTED_VALUE}" in str(scrubbed["ya_dump"])
    exc_text = str(scrubbed["exception"])
    assert "987654:XYZ_tok" not in exc_text
    assert "super_secret_jwt" not in exc_text
    assert "yandex_secret_key" not in exc_text

    # Processor order: scrub_sensitive_fields runs AFTER StackInfoRenderer and format_exc_info
    was_configured = structlog.is_configured()
    prev_cfg = structlog.get_config()
    prev_handlers = list(stdlib_logging.getLogger().handlers)
    try:
        configure_logging("INFO")
        processors = list(structlog.get_config()["processors"])
        exc_idx = processors.index(structlog.processors.format_exc_info)
        scrub_idx = processors.index(scrub_sensitive_fields)
        assert scrub_idx > exc_idx
    finally:
        structlog.reset_defaults()
        if was_configured:
            structlog.configure(**prev_cfg)
        root = stdlib_logging.getLogger()
        root.handlers.clear()
        for h in prev_handlers:
            root.addHandler(h)


async def test_def019_double_click_snooze_is_idempotent() -> None:

    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    pat_id = PatientId(uuid4())
    occ_id = OccurrenceId(uuid4())
    item_id = uuid4()
    next_send = clock.now() + timedelta(minutes=15)
    occ = ReminderOccurrence(
        id=occ_id,
        plan_item_id=item_id,
        patient_id=pat_id,
        due_at=clock.now() - timedelta(minutes=5),
        next_send_at=next_send,
        window_end=clock.now() + timedelta(minutes=60),
        status="snoozed",
        attempt=1,
        snooze_count=1,
    )
    patient = Patient(
        id=pat_id,
        pseudo_id=uuid4(),
        doctor_id=uuid4(),
        display_name="Пациент",
        timezone="Europe/Moscow",
        status="active",
        show_medication_names=False,
        created_at=clock.now(),
    )
    item = PlanItem(
        id=item_id,
        plan_version_id=uuid4(),
        kind="medication",
        title="Препарат",
        instructions="После еды",
        schedule={"times": ["09:00"]},
        window_minutes=60,
        remind_policy={
            "repeat_count": 1,
            "repeat_every_min": 15,
            "max_snoozes": 3,
            "snooze_minutes": 15,
        },
        escalation_policy={"consecutive_misses": 3, "rate_threshold": 0.7, "rate_window_days": 7},
    )

    class _SnoozeSession:
        def __init__(self) -> None:
            self.committed = False

        async def scalar(self, stmt: object) -> object:
            del stmt
            return occ

        async def get(self, model: object, ident: object) -> object:
            if model is Patient and ident == pat_id:
                return patient
            if model is PlanItem and ident == item_id:
                return item
            return None

        async def commit(self) -> None:
            self.committed = True

    class _SnoozeUoW:
        def __init__(self, session: _SnoozeSession) -> None:
            self.session = session

        async def __aenter__(self) -> _SnoozeUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def commit(self) -> None:
            await self.session.commit()

    sess = _SnoozeSession()
    res = await record_patient_action(
        cast(UnitOfWorkFactory, lambda: _SnoozeUoW(sess)),
        clock,
        patient_id=pat_id,
        occurrence_id=occ_id,
        action="snoozed",
    )
    assert res.changed is False
    assert res.status == "snoozed"
    assert res.message_key == "reminder_snoozed"
    assert res.next_send_at == next_send
    assert res.snooze_minutes == 15
    assert occ.snooze_count == 1
    assert sess.committed is False


async def test_def020_outbox_unexpected_stage2_exception_retries_then_dead() -> None:

    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    box_id = OutboxId(uuid4())
    pat_id = uuid4()
    doc_id = uuid4()
    patient = Patient(
        id=pat_id,
        pseudo_id=uuid4(),
        doctor_id=doc_id,
        display_name="Пациент",
        telegram_user_id=555777,
        timezone="Europe/Moscow",
        status="active",
        show_medication_names=False,
        created_at=clock.now(),
    )
    box = Outbox(
        id=box_id,
        recipient_type="patient",
        recipient_id=pat_id,
        payload=to_outbox_payload(OutboundMessage(text="Напоминание")),
        dedup_key=f"test:{box_id.hex}",
        status="pending",
        attempts=0,
        max_attempts=2,
        next_attempt_at=clock.now(),
        created_at=clock.now(),
    )

    class _CrashingChannel:
        async def send(self, *, chat_id: int, message: OutboundMessage) -> str | None:
            del chat_id, message
            raise RuntimeError("unexpected transport crash")

    class _OutboxSession:
        async def scalar(self, stmt: object) -> object:
            sql = str(stmt)
            if "INSERT INTO escalation" in sql:
                return uuid4()
            return box

        async def get(self, model: object, ident: object) -> object:
            if model is Patient and ident == pat_id:
                return patient
            return None

        def add(self, obj: object) -> None:
            del obj

        async def flush(self) -> None:
            return None

        async def commit(self) -> None:
            return None

    class _OutboxUoW:
        def __init__(self, session: _OutboxSession) -> None:
            self.session = session

        async def __aenter__(self) -> _OutboxUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def commit(self) -> None:
            await self.session.commit()

    uow_factory = cast(UnitOfWorkFactory, lambda: _OutboxUoW(_OutboxSession()))
    r1 = await deliver_outbox_item(
        uow_factory, clock, _CrashingChannel(), box_id, jitter_fn=lambda: 1.0
    )
    assert r1.outcome == "retry_scheduled"
    assert r1.attempts == 1
    assert box.last_error_code == "UNEXPECTED_DELIVERY_ERROR"
    assert r1.next_attempt_at is not None

    clock.set(r1.next_attempt_at)
    r2 = await deliver_outbox_item(
        uow_factory, clock, _CrashingChannel(), box_id, jitter_fn=lambda: 1.0
    )
    assert r2.outcome == "dead"
    assert r2.status == "dead"
    assert r2.attempts == 2
    assert r2.escalation_id is not None


async def test_def011_def043_maintenance_sweep_limits_and_active_retention() -> None:

    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    captured_sql: list[str] = []

    class _InspectSession:
        async def execute(self, stmt: object) -> SimpleNamespace:
            captured_sql.append(str(stmt))
            return SimpleNamespace(all=lambda: [])

        async def scalars(self, stmt: object) -> _AtomicTxScalars:
            captured_sql.append(str(stmt))
            return _AtomicTxScalars([])

        async def commit(self) -> None:
            return None

    class _InspectUoW:
        def __init__(self, session: _InspectSession) -> None:
            self.session = session

        async def __aenter__(self) -> _InspectUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def commit(self) -> None:
            await self.session.commit()

    uow_factory = cast(UnitOfWorkFactory, lambda: _InspectUoW(_InspectSession()))
    await sweep_pending_work_once(uow_factory, clock, NullTaskDispatcher())
    assert len(captured_sql) == 5
    assert SWEEP_BATCH_LIMIT == 500
    assert all("LIMIT" in sql.upper() for sql in captured_sql)

    captured_sql.clear()
    await run_cleanup_and_retention(uow_factory, clock, retention_days=90)
    retention_sql = captured_sql[-1]
    assert "checkin_response" in retention_sql
    assert "metric_entry" in retention_sql
    assert "FROM plan" in retention_sql


async def test_def028_list_patient_metrics_falls_back_to_completed_plan() -> None:

    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    doc_id = DoctorId(uuid4())
    pat_id = PatientId(uuid4())
    ver_id = uuid4()
    completed_plan = Plan(
        id=uuid4(),
        patient_id=pat_id,
        status="completed",
        current_version_id=ver_id,
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    mdef = MetricDef(
        id=uuid4(),
        plan_version_id=ver_id,
        key="body_temp",
        title="Температура тела",
        unit="°C",
        min_value=35.0,
        max_value=42.0,
        schedule=None,
    )

    class _MetricsSession:
        def __init__(self) -> None:
            self._scalars: list[object] = [pat_id, None, completed_plan]
            self._scalar_lists: list[list[object]] = [[mdef], []]

        async def scalar(self, stmt: object) -> object:
            del stmt
            return self._scalars.pop(0)

        async def scalars(self, stmt: object) -> _AtomicTxScalars:
            del stmt
            return _AtomicTxScalars(self._scalar_lists.pop(0))

    class _MetricsUoW:
        def __init__(self, session: _MetricsSession) -> None:
            self.session = session

        async def __aenter__(self) -> _MetricsUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

    res = await list_patient_metrics(
        cast(UnitOfWorkFactory, lambda: _MetricsUoW(_MetricsSession())),
        clock,
        doctor_id=doc_id,
        patient_id=pat_id,
    )
    assert len(res.definitions) == 1
    assert res.definitions[0].key == "body_temp"


def test_def018_def044_broker_stream_bounds_and_db_session_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    redis_broker = create_redis_broker("redis://localhost:6379/0")
    assert getattr(redis_broker, "maxlen", None) == 50_000
    assert getattr(redis_broker, "approximate", None) is True
    assert getattr(redis_broker, "consumer_id", None) == "0"

    captured_kwargs: dict[str, object] = {}

    def _fake_create_async_engine(url: str, **kwargs: object) -> object:
        captured_kwargs["url"] = url
        captured_kwargs.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(db_session, "create_async_engine", _fake_create_async_engine)
    db_session.create_engine("postgresql+asyncpg://user:pass@localhost:5432/adherence")
    assert captured_kwargs["pool_pre_ping"] is True
    assert captured_kwargs["pool_recycle"] == 1800
    assert captured_kwargs["connect_args"] == {"timeout": 5, "command_timeout": 15}

    captured_kwargs.clear()
    db_session.create_engine("sqlite+aiosqlite:///:memory:")
    assert captured_kwargs["pool_recycle"] == 1800
    assert captured_kwargs["connect_args"] == {}


async def test_def044_api_runtime_redis_timeouts_and_lifespan_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis_calls: list[dict[str, object]] = []
    closed_events: list[str] = []

    class _DummyRedis:
        async def aclose(self) -> None:
            closed_events.append("redis")

    def _fake_from_url(url: str, **kwargs: object) -> _DummyRedis:
        redis_calls.append({"url": url, **kwargs})
        return _DummyRedis()

    class _DummyPool:
        async def disconnect(self) -> None:
            closed_events.append("sched_pool")

    class _DummyScheduleSource:
        def __init__(self) -> None:
            self._connection_pool = _DummyPool()

        async def shutdown(self) -> None:
            closed_events.append("sched_shutdown")

    class _DummyBroker:
        async def shutdown(self) -> None:
            closed_events.append("broker_shutdown")

    class _DummyEngine:
        async def dispose(self) -> None:
            closed_events.append("engine_dispose")

    monkeypatch.setattr(aioredis.Redis, "from_url", _fake_from_url)
    monkeypatch.setattr(api_app, "create_engine", lambda _url: _DummyEngine())
    monkeypatch.setattr(api_app, "create_session_factory", lambda _eng: object())
    monkeypatch.setattr(api_app, "configure_logging", lambda _lvl: None)
    monkeypatch.setattr(
        worker_sched_mod, "create_schedule_source", lambda _cfg: _DummyScheduleSource()
    )
    monkeypatch.setattr(worker_broker_mod, "broker", _DummyBroker())

    app = create_app(
        settings=Settings(app_env="dev", uploads_dir=tmp_path),
    )
    async with app.router.lifespan_context(app):
        assert len(redis_calls) == 1
        assert redis_calls[0]["socket_timeout"] == 3.0
        assert redis_calls[0]["socket_connect_timeout"] == 3.0
        assert redis_calls[0]["max_connections"] == 50

    assert "sched_shutdown" in closed_events
    assert "sched_pool" in closed_events
    assert "broker_shutdown" in closed_events
    assert "redis" in closed_events
    assert "engine_dispose" in closed_events


async def test_r01_demo_safe_channel_adapter_intercepts_seed_ids_and_skips_prod(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    inner = FakeChannelAdapter()
    adapter = worker_broker_mod._DemoSafeChannelAdapter(inner)
    msg = OutboundMessage(text="Напоминание о приёме")

    assert await adapter.send(chat_id=910001, message=msg) == "demo-910001"
    assert await adapter.send(chat_id=920001, message=msg) == "demo-920001"
    assert inner.sent == []

    real_id = await adapter.send(chat_id=123456789, message=msg)
    assert real_id == "fake-1"
    assert len(inner.sent) == 1
    assert inner.sent[0].chat_id == 123456789

    monkeypatch.setattr(worker_broker_mod, "create_engine", lambda _url: SimpleNamespace())
    monkeypatch.setattr(worker_broker_mod, "create_session_factory", lambda _eng: object())
    monkeypatch.setattr(worker_broker_mod, "Bot", lambda token: SimpleNamespace(token=token))

    token = SecretStr("123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11")
    demo_rt = worker_broker_mod._build_default_runtime(
        Settings(app_env="demo", uploads_dir=tmp_path, telegram_bot_token=token)
    )
    assert isinstance(demo_rt.channel, worker_broker_mod._DemoSafeChannelAdapter)

    prod_rt = worker_broker_mod._build_default_runtime(
        Settings(app_env="prod", uploads_dir=tmp_path, telegram_bot_token=token)
    )
    assert isinstance(prod_rt.channel, TelegramChannelAdapter)
