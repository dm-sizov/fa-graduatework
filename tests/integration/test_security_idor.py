from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
import redis.asyncio as aioredis
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from api.app import create_app
from api.schemas import CreatePlanVersionRequest
from application.auth import (
    LOGIN_RL_KEY_PREFIX,
    DoctorTelegramBinder,
    RedisAuthStore,
    create_doctor,
)
from application.consultations import AttachmentInput, add_patient_message, open_consultation
from application.metrics import export_anonymized_csv
from application.onboarding import consume_invite, create_patient_and_invite, record_consents
from application.plans import (
    CreatePlanVersionCommand,
    create_plan_version,
    import_system_protocols,
)
from application.ports import NullTaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.ids import (
    ConsultationAttachmentId,
    ConsultationId,
    DoctorId,
    PatientId,
    PatientPseudoId,
)
from domain.protocol.schema import ProtocolSpec
from infrastructure.clock import MutableClock
from infrastructure.config import Settings
from infrastructure.db.models import DoctorAudit, ProtocolTemplate
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.protocol_files import load_protocol_file
from infrastructure.storage import AttachmentStorage

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROTOCOLS_DIR = PROJECT_ROOT / "protocols"

JPEG_A = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
JPEG_B = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x02\x00\x02\x00\x00\xff\xd9"


def _make_alembic_config(async_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", async_url)
    return cfg


@pytest.fixture(scope="module")
def postgres_async_url() -> Iterator[str]:
    with PostgresContainer("postgres:16.4-alpine") as pg:
        url = pg.get_connection_url(driver="asyncpg")
        command.upgrade(_make_alembic_config(url), "head")
        yield url


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    with RedisContainer("redis:7.4-alpine") as rc:
        host = rc.get_container_host_ip()
        port = rc.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"


@pytest_asyncio.fixture
async def db_engine(postgres_async_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(postgres_async_url)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def uow_factory(db_engine: AsyncEngine) -> UnitOfWorkFactory:
    return UnitOfWorkFactory(create_session_factory(db_engine))


@dataclass(frozen=True, slots=True)
class _PatientSeed:
    patient_id: PatientId
    pseudo_id: PatientPseudoId
    display_name: str
    telegram_user_id: int
    consultation_id: ConsultationId
    attachment_id: ConsultationAttachmentId


async def _seed_patient_world(
    uow_factory: UnitOfWorkFactory,
    clock: MutableClock,
    storage: AttachmentStorage,
    dispatcher: NullTaskDispatcher,
    *,
    doctor_id: DoctorId,
    display_name: str,
    telegram_user_id: int,
    spec: ProtocolSpec,
    jpeg_bytes: bytes,
) -> _PatientSeed:
    created = await create_patient_and_invite(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        display_name=display_name,
    )
    await consume_invite(
        uow_factory,
        clock,
        raw_token=created.raw_token,
        telegram_user_id=telegram_user_id,
    )
    await record_consents(
        uow_factory,
        clock,
        patient_id=created.patient_id,
        reminders_accepted=True,
        doctor_sharing_accepted=True,
        dispatcher=dispatcher,
    )
    await create_plan_version(
        uow_factory,
        clock,
        CreatePlanVersionCommand(
            doctor_id=doctor_id,
            patient_id=created.patient_id,
            spec=spec,
            change_note="Базовая версия плана",
        ),
        dispatcher=dispatcher,
    )
    cons = await open_consultation(
        uow_factory,
        clock,
        patient_id=created.patient_id,
        source="button",
        initial_text="Вопрос врачу",
        dispatcher=dispatcher,
    )
    msg = await add_patient_message(
        uow_factory,
        clock,
        patient_id=created.patient_id,
        consultation_id=cons.consultation_id,
        body="Прикрепил снимок",
        attachment=AttachmentInput(data=jpeg_bytes, content_type="image/jpeg"),
        storage=storage,
    )
    assert msg.attachment_id is not None
    return _PatientSeed(
        patient_id=created.patient_id,
        pseudo_id=created.patient_pseudo_id,
        display_name=display_name,
        telegram_user_id=telegram_user_id,
        consultation_id=cons.consultation_id,
        attachment_id=msg.attachment_id,
    )


async def _count_audit(
    uow_factory: UnitOfWorkFactory,
    *,
    action: str,
    actor_kind: str | None = None,
    doctor_id: UUID | None = None,
) -> int:
    async with uow_factory() as uow:
        query = select(func.count(DoctorAudit.id)).where(DoctorAudit.action == action)
        if actor_kind is not None:
            query = query.where(DoctorAudit.actor_kind == actor_kind)
        if doctor_id is not None:
            query = query.where(DoctorAudit.doctor_id == doctor_id)
        count = await uow.session.scalar(query)
        return int(count or 0)


def _plan_v2_payload() -> dict[str, object]:
    payload: dict[str, object] = {
        "change_note": "Коррекция режима приёма",
        "items": [
            {
                "kind": "medication",
                "title": "Приём препарата",
                "instructions": "Утром после еды",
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
        ],
    }
    CreatePlanVersionRequest.model_validate(payload)
    return payload


async def test_security_auth_csrf_rate_limit_idor_and_cli_csv(
    uow_factory: UnitOfWorkFactory,
    redis_url: str,
    tmp_path: Path,
) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    dispatcher = NullTaskDispatcher()
    redis_client = aioredis.Redis.from_url(redis_url, decode_responses=True)
    auth_store = RedisAuthStore(redis_client)

    try:
        await redis_client.flushdb()

        doc_a = await create_doctor(
            uow_factory,
            clock,
            name="Врач Карпов А.Н.",
            email="doc_a@example.test",
            password="PasswordAlpha123!",
        )
        doc_b = await create_doctor(
            uow_factory,
            clock,
            name="Врач Беляева Н.И.",
            email="doc_b@example.test",
            password="PasswordBeta123!",
        )
        assert await _count_audit(uow_factory, action="create_doctor", actor_kind="admin_cli") == 2

        imported = await import_system_protocols(uow_factory, clock, protocols_dir=PROTOCOLS_DIR)
        assert imported.loaded >= 3

        spec = load_protocol_file(PROTOCOLS_DIR / "post_op_recovery.yaml")
        pat_a = await _seed_patient_world(
            uow_factory,
            clock,
            storage,
            dispatcher,
            doctor_id=doc_a.id,
            display_name="Фролов Сергей Павлович",
            telegram_user_id=910001,
            spec=spec,
            jpeg_bytes=JPEG_A,
        )
        pat_b = await _seed_patient_world(
            uow_factory,
            clock,
            storage,
            dispatcher,
            doctor_id=doc_b.id,
            display_name="Захарова Оксана Дмитриевна",
            telegram_user_id=910002,
            spec=spec,
            jpeg_bytes=JPEG_B,
        )

        doc_b_private_template_id = uuid4()
        async with uow_factory() as uow:
            uow.session.add(
                ProtocolTemplate(
                    id=doc_b_private_template_id,
                    doctor_id=doc_b.id,
                    slug="doc_b_private_tpl",
                    title="Приватный шаблон Беляевой",
                    specialty="custom",
                    version="1.0.0",
                    body=spec.model_dump(mode="json", by_alias=True),
                    is_system=False,
                    is_illustrative=True,
                    created_at=clock.now(),
                )
            )
            await uow.commit()

        settings = Settings(
            app_env="test",
            uploads_dir=tmp_path,
            session_cookie_name="adh_session",
            session_ttl_hours=24,
            session_cookie_secure=False,
            telegram_bot_username="adherence_test_bot",
            llm_enabled=False,
        )
        app = create_app(
            settings=settings,
            uow_factory=uow_factory,
            clock=clock,
            auth_store=auth_store,
            storage=storage,
            dispatcher=dispatcher,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            unauth = await client.get("/api/v1/auth/me")
            assert unauth.status_code == 401
            assert unauth.json()["error"]["code"] == "UNAUTHORIZED"

            login_resp = await client.post(
                "/api/v1/auth/login",
                json={"email": "doc_a@example.test", "password": "PasswordAlpha123!"},
                headers={"X-Real-IP": "198.51.100.1"},
            )
            assert login_resp.status_code == 200
            set_cookie = login_resp.headers.get("set-cookie", "")
            assert "adh_session=" in set_cookie
            assert "httponly" in set_cookie.lower()
            assert "samesite=lax" in set_cookie.lower()
            csrf_token = str(login_resp.json()["csrf_token"])
            assert len(csrf_token) == 64
            session_cookie_value = client.cookies.get("adh_session")
            assert session_cookie_value is not None
            assert await _count_audit(uow_factory, action="login", doctor_id=doc_a.id) == 1

            me_resp = await client.get("/api/v1/auth/me")
            assert me_resp.status_code == 200
            me_body = me_resp.json()
            assert me_body["id"] == str(doc_a.id)
            assert me_body["telegram_bound"] is False
            assert me_body["llm_enabled"] is False
            assert me_body["global_llm_enabled"] is False
            assert me_body["csrf_token"] == csrf_token

            mutating_calls: list[tuple[str, str, dict[str, object] | None]] = [
                ("PATCH", "/api/v1/doctor/settings", {"llm_enabled": True}),
                ("POST", "/api/v1/doctor/telegram-bind-token", None),
                ("PATCH", f"/api/v1/patients/{pat_a.patient_id}", {"display_name": "Новое Имя"}),
                ("POST", f"/api/v1/patients/{pat_a.patient_id}/plan/versions", _plan_v2_payload()),
                ("POST", f"/api/v1/patients/{pat_a.patient_id}/plan/pause", {"paused": True}),
                ("POST", f"/api/v1/patients/{pat_a.patient_id}/plan/complete", None),
                ("POST", f"/api/v1/patients/{pat_a.patient_id}/consultations", {"body": "Вопрос"}),
                ("POST", "/api/v1/auth/logout", None),
            ]
            for method, path, payload in mutating_calls:
                no_csrf = await client.request(method, path, json=payload)
                assert no_csrf.status_code == 403
                assert no_csrf.json()["error"]["code"] == "CSRF_INVALID"

                bad_csrf = await client.request(
                    method,
                    path,
                    json=payload,
                    headers={"X-CSRF-Token": "0" * 64},
                )
                assert bad_csrf.status_code == 403
                assert bad_csrf.json()["error"]["code"] == "CSRF_INVALID"

            valid_headers = {"X-CSRF-Token": csrf_token}
            settings_resp = await client.patch(
                "/api/v1/doctor/settings",
                json={"llm_enabled": True},
                headers=valid_headers,
            )
            assert settings_resp.status_code == 200
            assert settings_resp.json()["doctor"]["llm_enabled"] is True
            assert (
                await _count_audit(uow_factory, action="update_doctor_settings", doctor_id=doc_a.id)
                == 1
            )

            for _ in range(5):
                bad_login = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "doc_b@example.test", "password": "WrongPassword!"},
                    headers={"X-Real-IP": "198.51.100.20"},
                )
                assert bad_login.status_code == 401
            rate_limited = await client.post(
                "/api/v1/auth/login",
                json={"email": "doc_b@example.test", "password": "WrongPassword!"},
                headers={"X-Real-IP": "198.51.100.20"},
            )
            assert rate_limited.status_code == 429
            assert rate_limited.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
            assert rate_limited.headers["Retry-After"] == "60"
            rl_key = f"{LOGIN_RL_KEY_PREFIX}198.51.100.20:doc_b@example.test"
            rl_ttl = int(await redis_client.ttl(rl_key))
            assert 1 <= rl_ttl <= 60

            bind_resp = await client.post(
                "/api/v1/doctor/telegram-bind-token", headers=valid_headers
            )
            assert bind_resp.status_code == 201
            bind_url = str(bind_resp.json()["bind_url"])
            assert "doc_" in bind_url
            raw_bind_token = bind_url.split("doc_", 1)[1]

            binder = DoctorTelegramBinder(uow_factory, clock, auth_store)
            bound_ok = await binder.bind_doctor_telegram(
                raw_token=raw_bind_token, telegram_chat_id=777001
            )
            assert bound_ok.bound is True
            assert bound_ok.doctor_id == doc_a.id
            assert await _count_audit(uow_factory, action="bind_telegram", doctor_id=doc_a.id) == 1

            bound_replay = await binder.bind_doctor_telegram(
                raw_token=raw_bind_token, telegram_chat_id=777001
            )
            assert bound_replay.bound is False

            me_after_bind = await client.get("/api/v1/auth/me")
            assert me_after_bind.status_code == 200
            assert me_after_bind.json()["telegram_bound"] is True

            idor_get_plans = await client.get(f"/api/v1/patients/{pat_b.patient_id}/plan/versions")
            assert idor_get_plans.status_code == 404

            idor_post_plan = await client.post(
                f"/api/v1/patients/{pat_b.patient_id}/plan/versions",
                json=_plan_v2_payload(),
                headers=valid_headers,
            )
            assert idor_post_plan.status_code == 404

            idor_foreign_tpl = await client.post(
                f"/api/v1/patients/{pat_a.patient_id}/plan/versions",
                json={**_plan_v2_payload(), "template_id": str(doc_b_private_template_id)},
                headers=valid_headers,
            )
            assert idor_foreign_tpl.status_code == 404
            assert idor_foreign_tpl.json()["error"]["code"] == "NOT_FOUND"

            idor_pause = await client.post(
                f"/api/v1/patients/{pat_b.patient_id}/plan/pause",
                json={"paused": True},
                headers=valid_headers,
            )
            assert idor_pause.status_code == 404

            idor_patch_pat = await client.patch(
                f"/api/v1/patients/{pat_b.patient_id}",
                json={"display_name": "Чужое Имя"},
                headers=valid_headers,
            )
            assert idor_patch_pat.status_code == 404
            assert idor_patch_pat.json()["error"]["code"] == "NOT_FOUND"

            idor_complete_plan = await client.post(
                f"/api/v1/patients/{pat_b.patient_id}/plan/complete",
                headers=valid_headers,
            )
            assert idor_complete_plan.status_code == 404
            assert idor_complete_plan.json()["error"]["code"] == "NOT_FOUND"

            idor_open_cons = await client.post(
                f"/api/v1/patients/{pat_b.patient_id}/consultations",
                json={"body": "Попытка доступа"},
                headers=valid_headers,
            )
            assert idor_open_cons.status_code == 404
            assert idor_open_cons.json()["error"]["code"] == "NOT_FOUND"

            idor_cons_filter = await client.get(
                "/api/v1/consultations",
                params={"patient_id": str(pat_b.patient_id)},
            )
            assert idor_cons_filter.status_code == 200
            assert idor_cons_filter.json()["items"] == []

            for denied_act in ("update_patient", "complete_plan", "open_consultation"):
                assert await _count_audit(uow_factory, action=denied_act, doctor_id=doc_a.id) == 0

            idor_att_b = await client.get(
                f"/api/v1/consultations/{pat_b.consultation_id}/attachments/{pat_b.attachment_id}"
            )
            assert idor_att_b.status_code == 404

            idor_cross_cons = await client.get(
                f"/api/v1/consultations/{pat_a.consultation_id}/attachments/{pat_b.attachment_id}"
            )
            assert idor_cross_cons.status_code == 404

            own_versions = await client.get(f"/api/v1/patients/{pat_a.patient_id}/plan/versions")
            assert own_versions.status_code == 200
            assert len(own_versions.json()["items"]) == 1

            created_v2 = await client.post(
                f"/api/v1/patients/{pat_a.patient_id}/plan/versions",
                json=_plan_v2_payload(),
                headers=valid_headers,
            )
            assert created_v2.status_code == 201
            assert created_v2.json()["version_number"] == 2
            assert (
                await _count_audit(uow_factory, action="create_plan_version", doctor_id=doc_a.id)
                == 2
            )

            paused_resp = await client.post(
                f"/api/v1/patients/{pat_a.patient_id}/plan/pause",
                json={"paused": True},
                headers=valid_headers,
            )
            assert paused_resp.status_code == 200
            assert paused_resp.json() == {"status": "paused"}
            assert await _count_audit(uow_factory, action="pause_patient", doctor_id=doc_a.id) == 1

            resumed_resp = await client.post(
                f"/api/v1/patients/{pat_a.patient_id}/plan/pause",
                json={"paused": False},
                headers=valid_headers,
            )
            assert resumed_resp.status_code == 200
            assert resumed_resp.json() == {"status": "active"}
            assert await _count_audit(uow_factory, action="resume_patient", doctor_id=doc_a.id) == 1

            own_att = await client.get(
                f"/api/v1/consultations/{pat_a.consultation_id}/attachments/{pat_a.attachment_id}"
            )
            assert own_att.status_code == 200
            assert own_att.headers["content-type"].startswith("image/jpeg")
            assert own_att.headers["Content-Disposition"] == "inline"
            assert own_att.headers["X-Content-Type-Options"] == "nosniff"
            assert own_att.headers["Cache-Control"] == "private, no-store"
            assert own_att.content == JPEG_A
            assert (
                await _count_audit(uow_factory, action="download_attachment", doctor_id=doc_a.id)
                == 1
            )

            live_resp = await client.get("/api/v1/health/live")
            assert live_resp.status_code == 200
            assert live_resp.json() == {"status": "ok"}

            ready_resp = await client.get("/api/v1/health/ready")
            assert ready_resp.status_code == 200
            assert ready_resp.json() == {"status": "ok", "db": True, "redis": True}

            logout_resp = await client.post("/api/v1/auth/logout", headers=valid_headers)
            assert logout_resp.status_code == 204
            assert await _count_audit(uow_factory, action="logout", doctor_id=doc_a.id) == 1

            reused_resp = await client.get(
                "/api/v1/auth/me", headers={"Cookie": f"adh_session={session_cookie_value}"}
            )
            assert reused_resp.status_code == 401

            relogin_resp = await client.post(
                "/api/v1/auth/login",
                json={"email": "doc_a@example.test", "password": "PasswordAlpha123!"},
                headers={"X-Real-IP": "198.51.100.2"},
            )
            assert relogin_resp.status_code == 200
            assert (await client.get("/api/v1/auth/me")).status_code == 200

            clock.advance(timedelta(hours=25))
            expired_resp = await client.get("/api/v1/auth/me")
            assert expired_resp.status_code == 401
            assert expired_resp.json()["error"]["code"] == "UNAUTHORIZED"

        csv_text = await export_anonymized_csv(uow_factory, clock, doctor_id=None, days=30)
        assert str(pat_a.pseudo_id) in csv_text
        assert str(pat_b.pseudo_id) in csv_text
        assert pat_a.display_name not in csv_text
        assert pat_b.display_name not in csv_text
        assert str(pat_a.telegram_user_id) not in csv_text
        assert str(pat_b.telegram_user_id) not in csv_text
        assert await _count_audit(uow_factory, action="export_csv", actor_kind="admin_cli") == 1
    finally:
        await redis_client.aclose()
