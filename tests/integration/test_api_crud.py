from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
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
from api.schemas import (
    CloseConsultationRequest,
    CreateConsultationMessageRequest,
    CreateDoctorConsultationRequest,
    CreatePatientRequest,
    DoctorSettingsUpdateRequest,
    UpdatePatientRequest,
)
from application.auth import RedisAuthStore, create_doctor
from application.consultations import AttachmentInput, add_patient_message, open_consultation
from application.escalations import create_escalation
from application.onboarding import consume_invite, create_patient_and_invite, record_consents
from application.plans import import_system_protocols
from application.ports import NullTaskDispatcher
from application.reminders import materialize_all
from application.uow import UnitOfWorkFactory
from domain.escalation import EscalationReason
from domain.ids import ConsultationId, DoctorId, LlmArtifactId, PatientId
from domain.protocol.schema import TriageLevel
from infrastructure.clock import MutableClock
from infrastructure.config import Settings
from infrastructure.db.models import (
    CheckinDef,
    CheckinResponse,
    DoctorAudit,
    EventLog,
    Invite,
    MetricDef,
    MetricEntry,
    Outbox,
    Patient,
    Plan,
    PlanItem,
    ProtocolTemplate,
    ReminderOccurrence,
    TriageSession,
)
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.protocol_files import load_protocol_file
from infrastructure.storage import AttachmentStorage

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROTOCOLS_DIR = PROJECT_ROOT / "protocols"

VALID_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


class _RecordingTaskDispatcher(NullTaskDispatcher):
    """Фиксирует поставленные в очередь идентификаторы LLM-артефактов."""

    def __init__(self) -> None:
        self.enqueued_llm_artifacts: list[LlmArtifactId] = []

    async def enqueue_llm_artifact(self, artifact_id: LlmArtifactId) -> None:
        self.enqueued_llm_artifacts.append(artifact_id)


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


async def _count_audit(
    uow_factory: UnitOfWorkFactory,
    *,
    action: str,
    doctor_id: UUID | None = None,
    entity_id: UUID | None = None,
) -> int:
    async with uow_factory() as uow:
        stmt = select(func.count(DoctorAudit.id)).where(DoctorAudit.action == action)
        if doctor_id is not None:
            stmt = stmt.where(DoctorAudit.doctor_id == doctor_id)
        if entity_id is not None:
            stmt = stmt.where(DoctorAudit.entity_id == entity_id)
        return int((await uow.session.scalar(stmt)) or 0)


async def _count_patients(uow_factory: UnitOfWorkFactory, *, doctor_id: DoctorId) -> int:
    async with uow_factory() as uow:
        stmt = select(func.count(Patient.id)).where(Patient.doctor_id == doctor_id)
        return int((await uow.session.scalar(stmt)) or 0)


async def _seed_triage_and_metrics(
    uow_factory: UnitOfWorkFactory,
    clock: MutableClock,
    *,
    patient_id: PatientId,
) -> None:
    async with uow_factory() as uow:
        plan = await uow.session.scalar(
            select(Plan)
            .where(Plan.patient_id == patient_id, Plan.status == "active")
            .order_by(Plan.created_at.desc())
            .limit(1)
        )
        assert plan is not None and plan.current_version_id is not None
        plan_ver_id = plan.current_version_id
        metric_defs = (
            await uow.session.scalars(
                select(MetricDef).where(MetricDef.plan_version_id == plan_ver_id)
            )
        ).all()
        def_by_key = {row.key: row.id for row in metric_defs}
        assert "pain_0_10" in def_by_key and "body_temp" in def_by_key

        cdef = await uow.session.scalar(
            select(CheckinDef).where(CheckinDef.plan_version_id == plan_ver_id).limit(1)
        )
        pitem = await uow.session.scalar(
            select(PlanItem).where(PlanItem.plan_version_id == plan_ver_id).limit(1)
        )
        assert cdef is not None and pitem is not None

        t0 = clock.now()
        uow.session.add(
            CheckinResponse(
                id=uuid4(),
                patient_id=patient_id,
                checkin_def_id=cdef.id,
                answers={"bleeding": False, "pain_0_10": 2},
                submitted_at=t0 - timedelta(minutes=12),
            )
        )
        occ_taken_id = uuid4()
        occ_skip_id = uuid4()
        uow.session.add(
            ReminderOccurrence(
                id=occ_taken_id,
                plan_item_id=pitem.id,
                patient_id=patient_id,
                due_at=t0 - timedelta(days=2),
                next_send_at=t0 - timedelta(days=2),
                window_end=t0 - timedelta(days=2) + timedelta(minutes=60),
                status="taken",
                attempt=1,
                snooze_count=0,
                first_sent_at=t0 - timedelta(days=2),
                closed_at=t0 - timedelta(days=2) + timedelta(minutes=5),
            )
        )
        uow.session.add(
            ReminderOccurrence(
                id=occ_skip_id,
                plan_item_id=pitem.id,
                patient_id=patient_id,
                due_at=t0 - timedelta(days=1),
                next_send_at=t0 - timedelta(days=1),
                window_end=t0 - timedelta(days=1) + timedelta(minutes=60),
                status="skipped",
                attempt=1,
                snooze_count=0,
                first_sent_at=t0 - timedelta(days=1),
                closed_at=t0 - timedelta(days=1) + timedelta(minutes=10),
            )
        )
        pat_row = await uow.session.get(Patient, patient_id)
        assert pat_row is not None
        uow.session.add(
            EventLog(
                id=uuid4(),
                at=t0 - timedelta(days=1) + timedelta(minutes=11),
                actor_type="patient",
                actor_id=None,
                patient_pseudo_id=pat_row.pseudo_id,
                type="skip_reason_recorded",
                payload={"occurrence_id": str(occ_skip_id), "reason": "side_effect"},
            )
        )
        uow.session.add(
            TriageSession(
                id=uuid4(),
                patient_id=patient_id,
                plan_version_id=plan_ver_id,
                trigger="checkin",
                inputs={"pain_0_10": 2},
                level="ok",
                rule_ids=[],
                reason="default_ok",
                message_key="triage_ok",
                created_at=t0 - timedelta(minutes=10),
            )
        )
        uow.session.add(
            TriageSession(
                id=uuid4(),
                patient_id=patient_id,
                plan_version_id=plan_ver_id,
                trigger="metric",
                inputs={"pain_0_10": 6},
                level="watch",
                rule_ids=["pain_watch"],
                reason="moderate_pain",
                message_key="triage_watch",
                created_at=t0 - timedelta(minutes=5),
            )
        )
        uow.session.add(
            MetricEntry(
                id=uuid4(),
                patient_id=patient_id,
                metric_def_id=def_by_key["pain_0_10"],
                metric_key="pain_0_10",
                value=5.0,
                measured_at=t0 - timedelta(minutes=8),
                source="telegram",
            )
        )
        uow.session.add(
            MetricEntry(
                id=uuid4(),
                patient_id=patient_id,
                metric_def_id=def_by_key["body_temp"],
                metric_key="body_temp",
                value=36.8,
                measured_at=t0 - timedelta(minutes=4),
                source="telegram",
            )
        )
        await uow.commit()


async def _login_client(
    client: httpx.AsyncClient,
    *,
    email: str,
    password: str,
    client_ip: str,
) -> tuple[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers={"X-Real-IP": client_ip},
    )
    assert resp.status_code == 200
    csrf = str(resp.json()["csrf_token"])
    cookie_val = client.cookies.get("adh_session")
    assert cookie_val is not None
    return csrf, cookie_val


async def test_api_full_crud_pagination_csv_llm_and_idor(
    uow_factory: UnitOfWorkFactory,
    redis_url: str,
    tmp_path: Path,
) -> None:
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    dispatcher = _RecordingTaskDispatcher()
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

        imported = await import_system_protocols(uow_factory, clock, protocols_dir=PROTOCOLS_DIR)
        assert imported.loaded >= 3

        spec = load_protocol_file(PROTOCOLS_DIR / "post_op_recovery.yaml")
        doc_b_tpl_id = uuid4()
        async with uow_factory() as uow:
            sys_tpl_id = await uow.session.scalar(
                select(ProtocolTemplate.id).where(
                    ProtocolTemplate.slug == "post_op_recovery",
                    ProtocolTemplate.is_system.is_(True),
                )
            )
            assert sys_tpl_id is not None
            uow.session.add(
                ProtocolTemplate(
                    id=doc_b_tpl_id,
                    doctor_id=doc_b.id,
                    slug="doc_b_private_crud",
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

        pat_b = await create_patient_and_invite(
            uow_factory,
            clock,
            doctor_id=doc_b.id,
            display_name="Романов Д.С.",
        )

        settings_off = Settings(
            app_env="test",
            uploads_dir=tmp_path,
            session_cookie_name="adh_session",
            session_ttl_hours=24,
            session_cookie_secure=False,
            telegram_bot_username="adherence_test_bot",
            llm_enabled=False,
        )
        app_off = create_app(
            settings=settings_off,
            uow_factory=uow_factory,
            clock=clock,
            auth_store=auth_store,
            storage=storage,
            dispatcher=dispatcher,
        )

        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_off), base_url="http://testserver"
            ) as client_a,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_off), base_url="http://testserver"
            ) as client_b,
        ):
            csrf_a, cookie_a = await _login_client(
                client_a,
                email="doc_a@example.test",
                password="PasswordAlpha123!",
                client_ip="198.51.100.11",
            )
            csrf_b, cookie_b = await _login_client(
                client_b,
                email="doc_b@example.test",
                password="PasswordBeta123!",
                client_ip="198.51.100.12",
            )
            headers_a = {"X-CSRF-Token": csrf_a}

            proto_list = await client_a.get("/api/v1/protocols")
            assert proto_list.status_code == 200
            proto_ids = {item["id"] for item in proto_list.json()["items"]}
            assert str(sys_tpl_id) in proto_ids
            assert str(doc_b_tpl_id) not in proto_ids

            proto_detail = await client_a.get(f"/api/v1/protocols/{sys_tpl_id}")
            assert proto_detail.status_code == 200
            assert proto_detail.json()["body"]["slug"] == "post_op_recovery"

            proto_foreign = await client_a.get(f"/api/v1/protocols/{doc_b_tpl_id}")
            assert proto_foreign.status_code == 404
            assert proto_foreign.json()["error"]["code"] == "NOT_FOUND"

            # Пациенты: создание, проверка чужого шаблона, LIKE-экранирование и пагинация
            plain_payload: dict[str, object] = {
                "display_name": "Фролов С.П.",
                "timezone": "Europe/Moscow",
                "quiet_hours": {"start": "22:00", "end": "07:00"},
            }
            CreatePatientRequest.model_validate(plain_payload)
            r_plain = await client_a.post("/api/v1/patients", json=plain_payload, headers=headers_a)
            assert r_plain.status_code == 201
            plain_body = r_plain.json()
            assert plain_body["plan"] is None
            plain_invite_url = str(plain_body["invite_url"])
            assert plain_invite_url
            pat_plain_id = PatientId(UUID(plain_body["patient"]["id"]))

            clock.advance(timedelta(minutes=1))
            tpl_payload: dict[str, object] = {
                "display_name": "Егорова М.В.",
                "timezone": "Europe/Moscow",
                "template_id": str(sys_tpl_id),
            }
            CreatePatientRequest.model_validate(tpl_payload)
            r_tpl = await client_a.post("/api/v1/patients", json=tpl_payload, headers=headers_a)
            assert r_tpl.status_code == 201
            tpl_body = r_tpl.json()
            assert tpl_body["plan"] is not None
            assert tpl_body["plan"]["status"] == "active"
            assert tpl_body["plan"]["current_version_number"] == 1
            initial_invite_url = str(tpl_body["invite_url"])
            assert initial_invite_url
            pat_plan_id = PatientId(UUID(tpl_body["patient"]["id"]))
            pat_plan_pseudo = str(tpl_body["patient"]["pseudo_id"])
            assert tpl_body["patient"]["telegram_connected"] is False
            assert "telegram_user_id" not in tpl_body["patient"]

            assert await _count_patients(uow_factory, doctor_id=doc_a.id) == 2
            foreign_tpl_payload: dict[str, object] = {
                "display_name": "Тимофеев В.О.",
                "timezone": "Europe/Moscow",
                "template_id": str(doc_b_tpl_id),
            }
            CreatePatientRequest.model_validate(foreign_tpl_payload)
            r_orphan = await client_a.post(
                "/api/v1/patients", json=foreign_tpl_payload, headers=headers_a
            )
            assert r_orphan.status_code == 404
            assert r_orphan.json()["error"]["code"] == "NOT_FOUND"
            assert await _count_patients(uow_factory, doctor_id=doc_a.id) == 2

            clock.advance(timedelta(minutes=1))
            pct_payload: dict[str, object] = {
                "display_name": "Захарова О.Д. (100%)",
                "timezone": "Europe/Moscow",
            }
            CreatePatientRequest.model_validate(pct_payload)
            r_pct = await client_a.post("/api/v1/patients", json=pct_payload, headers=headers_a)
            assert r_pct.status_code == 201
            pat_pct_id = str(r_pct.json()["patient"]["id"])

            r_search = await client_a.get("/api/v1/patients", params={"search": "100%"})
            assert r_search.status_code == 200
            search_items = r_search.json()["items"]
            assert len(search_items) == 1
            assert search_items[0]["id"] == pat_pct_id

            r_status = await client_a.get("/api/v1/patients", params={"status": "invited"})
            assert r_status.status_code == 200
            assert len(r_status.json()["items"]) == 3

            p1 = await client_a.get("/api/v1/patients", params={"limit": 2})
            assert p1.status_code == 200
            p1_body = p1.json()
            assert len(p1_body["items"]) == 2
            assert p1_body["next_cursor"] is not None

            p2 = await client_a.get(
                "/api/v1/patients", params={"limit": 2, "cursor": p1_body["next_cursor"]}
            )
            assert p2.status_code == 200
            p2_body = p2.json()
            assert len(p2_body["items"]) == 1
            assert p2_body["next_cursor"] is None
            page_ids = [item["id"] for item in p1_body["items"] + p2_body["items"]]
            assert len(set(page_ids)) == 3

            r_bad_cur = await client_a.get("/api/v1/patients", params={"cursor": "bad!!!"})
            assert r_bad_cur.status_code == 422
            assert r_bad_cur.json()["error"]["code"] == "INVALID_CURSOR"

            r_detail = await client_a.get(f"/api/v1/patients/{pat_plan_id}")
            assert r_detail.status_code == 200
            detail_body = r_detail.json()
            assert detail_body["active_plan"] is not None
            assert detail_body["adherence_summary"]["period_days"] == 30
            assert "recent_checkins" in detail_body
            assert "recent_metrics" in detail_body
            assert "recent_triage" in detail_body
            assert "open_escalations" in detail_body
            assert (
                await _count_audit(
                    uow_factory,
                    action="view_patient",
                    doctor_id=doc_a.id,
                    entity_id=pat_plan_id,
                )
                == 1
            )

            clock.advance(timedelta(minutes=1))
            r_inv = await client_a.post(
                f"/api/v1/patients/{pat_plan_id}/invites", headers=headers_a
            )
            assert r_inv.status_code == 201
            reissued_invite_url = str(r_inv.json()["invite_url"])
            assert reissued_invite_url != initial_invite_url
            async with uow_factory() as uow:
                active_invites = int(
                    (
                        await uow.session.scalar(
                            select(func.count(Invite.id)).where(
                                Invite.patient_id == pat_plan_id,
                                Invite.used_at.is_(None),
                                Invite.expires_at > clock.now(),
                            )
                        )
                    )
                    or 0
                )
                assert active_invites == 1

            await _seed_triage_and_metrics(uow_factory, clock, patient_id=pat_plan_id)

            tr1 = await client_a.get(f"/api/v1/patients/{pat_plan_id}/triage", params={"limit": 1})
            assert tr1.status_code == 200
            tr1_body = tr1.json()
            assert len(tr1_body["items"]) == 1
            assert tr1_body["next_cursor"] is not None
            tr2 = await client_a.get(
                f"/api/v1/patients/{pat_plan_id}/triage",
                params={"limit": 1, "cursor": tr1_body["next_cursor"]},
            )
            assert tr2.status_code == 200
            tr2_body = tr2.json()
            assert len(tr2_body["items"]) == 1
            assert tr2_body["next_cursor"] is None
            assert tr1_body["items"][0]["id"] != tr2_body["items"][0]["id"]

            r_met = await client_a.get(
                f"/api/v1/patients/{pat_plan_id}/metrics",
                params={"metric_key": "pain_0_10", "days": 30},
            )
            assert r_met.status_code == 200
            met_body = r_met.json()
            assert {d["key"] for d in met_body["definitions"]} == {"body_temp", "pain_0_10"}
            assert len(met_body["entries"]) == 1
            assert met_body["entries"][0]["metric_key"] == "pain_0_10"

            cons1 = await open_consultation(
                uow_factory,
                clock,
                patient_id=pat_plain_id,
                source="button",
                initial_text="Первый вопрос",
                dispatcher=dispatcher,
            )
            clock.advance(timedelta(minutes=1))
            cons2 = await open_consultation(
                uow_factory,
                clock,
                patient_id=pat_plan_id,
                source="button",
                initial_text="Вопрос по шву",
                dispatcher=dispatcher,
            )
            clock.advance(timedelta(seconds=10))
            att_msg = await add_patient_message(
                uow_factory,
                clock,
                patient_id=pat_plan_id,
                consultation_id=cons2.consultation_id,
                body="Фото области шва",
                attachment=AttachmentInput(data=VALID_JPEG, content_type="image/jpeg"),
                storage=storage,
            )
            assert att_msg.attachment_id is not None
            cons_id: ConsultationId = cons2.consultation_id

            cl1 = await client_a.get(
                "/api/v1/consultations", params={"status": "queued", "limit": 1}
            )
            assert cl1.status_code == 200
            cl1_body = cl1.json()
            assert len(cl1_body["items"]) == 1
            assert cl1_body["next_cursor"] is not None
            cl2 = await client_a.get(
                "/api/v1/consultations",
                params={"status": "queued", "limit": 1, "cursor": cl1_body["next_cursor"]},
            )
            assert cl2.status_code == 200
            cl2_body = cl2.json()
            assert len(cl2_body["items"]) == 1
            assert cl2_body["next_cursor"] is None
            assert {cl1_body["items"][0]["id"], cl2_body["items"][0]["id"]} == {
                str(cons1.consultation_id),
                str(cons_id),
            }

            r_cd = await client_a.get(f"/api/v1/consultations/{cons_id}")
            assert r_cd.status_code == 200
            cd_body = r_cd.json()
            assert len(cd_body["messages"]) == 2
            att_msgs = [msg for msg in cd_body["messages"] if msg["id"] == str(att_msg.message_id)]
            assert len(att_msgs) == 1
            assert len(att_msgs[0]["attachments"]) == 1
            assert att_msgs[0]["attachments"][0]["id"] == str(att_msg.attachment_id)
            assert (
                await _count_audit(
                    uow_factory,
                    action="view_consultation",
                    doctor_id=doc_a.id,
                    entity_id=cons_id,
                )
                == 1
            )

            reply_payload: dict[str, object] = {
                "body": "Наблюдайте динамику и приходите на осмотр."
            }
            CreateConsultationMessageRequest.model_validate(reply_payload)
            r_reply = await client_a.post(
                f"/api/v1/consultations/{cons_id}/messages",
                json=reply_payload,
                headers=headers_a,
            )
            assert r_reply.status_code == 201
            assert r_reply.json()["message"]["author"] == "doctor"

            r_cd_after_reply = await client_a.get(f"/api/v1/consultations/{cons_id}")
            assert r_cd_after_reply.status_code == 200
            assert r_cd_after_reply.json()["consultation"]["status"] == "answered"
            assert r_cd_after_reply.json()["consultation"]["first_response_at"] is not None

            close_payload: dict[str, object] = {
                "outcome": "remote_resolved",
                "closing_note": "Рекомендации выданы.",
            }
            CloseConsultationRequest.model_validate(close_payload)
            r_close = await client_a.post(
                f"/api/v1/consultations/{cons_id}/close",
                json=close_payload,
                headers=headers_a,
            )
            assert r_close.status_code == 200
            assert r_close.json()["consultation"]["status"] == "closed"
            assert r_close.json()["consultation"]["outcome"] == "remote_resolved"

            r_close_replay = await client_a.post(
                f"/api/v1/consultations/{cons_id}/close",
                json={"outcome": "remote_resolved"},
                headers=headers_a,
            )
            assert r_close_replay.status_code == 200

            r_close_conflict = await client_a.post(
                f"/api/v1/consultations/{cons_id}/close",
                json={"outcome": "visit_required"},
                headers=headers_a,
            )
            assert r_close_conflict.status_code == 409
            assert r_close_conflict.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            r_reply_closed = await client_a.post(
                f"/api/v1/consultations/{cons_id}/messages",
                json={"body": "Повторный ответ"},
                headers=headers_a,
            )
            assert r_reply_closed.status_code == 409
            assert r_reply_closed.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            esc1 = await create_escalation(
                uow_factory,
                clock,
                patient_id=pat_plan_id,
                reason=EscalationReason.RED_FLAG,
                level=TriageLevel.URGENT,
                context={"source": "triage"},
                dispatcher=dispatcher,
            )
            clock.advance(timedelta(minutes=1))
            esc2 = await create_escalation(
                uow_factory,
                clock,
                patient_id=pat_plan_id,
                reason=EscalationReason.MISS_STREAK,
                level=TriageLevel.CONTACT_DOCTOR,
                context={"streak": 3},
                dispatcher=dispatcher,
            )

            r_esc_rf = await client_a.get(
                "/api/v1/escalations",
                params={"status": "open", "reason": "red_flag", "limit": 1},
            )
            assert r_esc_rf.status_code == 200
            assert len(r_esc_rf.json()["items"]) == 1
            assert r_esc_rf.json()["items"][0]["id"] == str(esc1.escalation_id)
            assert r_esc_rf.json()["next_cursor"] is None

            r_esc_p1 = await client_a.get(
                "/api/v1/escalations", params={"status": "open", "limit": 1}
            )
            assert r_esc_p1.status_code == 200
            assert r_esc_p1.json()["next_cursor"] is not None
            r_esc_p2 = await client_a.get(
                "/api/v1/escalations",
                params={"status": "open", "limit": 1, "cursor": r_esc_p1.json()["next_cursor"]},
            )
            assert r_esc_p2.status_code == 200
            assert len(r_esc_p2.json()["items"]) == 1
            assert r_esc_p2.json()["next_cursor"] is None

            r_ack = await client_a.post(
                f"/api/v1/escalations/{esc1.escalation_id}/ack", headers=headers_a
            )
            assert r_ack.status_code == 200
            assert r_ack.json()["escalation"]["status"] == "ack"
            r_ack_replay = await client_a.post(
                f"/api/v1/escalations/{esc1.escalation_id}/ack", headers=headers_a
            )
            assert r_ack_replay.status_code == 200

            r_esc_close = await client_a.post(
                f"/api/v1/escalations/{esc1.escalation_id}/close", headers=headers_a
            )
            assert r_esc_close.status_code == 200
            assert r_esc_close.json()["escalation"]["status"] == "closed"

            r_ack_closed = await client_a.post(
                f"/api/v1/escalations/{esc1.escalation_id}/ack", headers=headers_a
            )
            assert r_ack_closed.status_code == 409
            assert r_ack_closed.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            # Метрики и обезличенный CSV
            r_ov = await client_a.get("/api/v1/metrics/overview", params={"days": 30})
            assert r_ov.status_code == 200
            ov_body = r_ov.json()
            assert isinstance(ov_body["open_escalations"], int)
            assert isinstance(ov_body["open_consultations"], int)
            assert isinstance(ov_body["escalations_by_reason"], dict)
            assert isinstance(ov_body["daily_series"], list)

            r_csv = await client_a.get("/api/v1/metrics/export.csv", params={"days": 30})
            assert r_csv.status_code == 200
            assert r_csv.headers["content-type"].startswith("text/csv; charset=utf-8")
            assert (
                r_csv.headers["content-disposition"]
                == 'attachment; filename="adherence_metrics.csv"'
            )
            assert r_csv.headers["x-content-type-options"] == "nosniff"
            assert r_csv.headers["cache-control"] == "private, no-store"
            csv_text = r_csv.text
            assert pat_plan_pseudo in csv_text
            assert str(pat_b.patient_pseudo_id) not in csv_text
            assert "Егорова М.В." not in csv_text
            assert "Романов Д.С." not in csv_text
            assert "telegram_user_id" not in csv_text

            # LLM выключен глобально -> 409 FEATURE_DISABLED
            r_llm_d_off = await client_a.post(
                f"/api/v1/consultations/{cons_id}/llm-draft", headers=headers_a
            )
            assert r_llm_d_off.status_code == 409
            assert r_llm_d_off.json()["error"]["code"] == "FEATURE_DISABLED"

            r_llm_s_off = await client_a.post(
                f"/api/v1/patients/{pat_plan_id}/llm-summary", headers=headers_a
            )
            assert r_llm_s_off.status_code == 409
            assert r_llm_s_off.json()["error"]["code"] == "FEATURE_DISABLED"

        # LLM включён глобально: выключен для врача (409), затем включён (202 pending)
        settings_on = Settings(
            app_env="test",
            uploads_dir=tmp_path,
            session_cookie_name="adh_session",
            session_ttl_hours=24,
            session_cookie_secure=False,
            telegram_bot_username="adherence_test_bot",
            llm_enabled=True,
            llm_provider="fake",
        )
        app_on = create_app(
            settings=settings_on,
            uow_factory=uow_factory,
            clock=clock,
            auth_store=auth_store,
            storage=storage,
            dispatcher=dispatcher,
        )

        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_on), base_url="http://testserver"
            ) as client_a_on,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_on), base_url="http://testserver"
            ) as client_b_on,
        ):
            client_a_on.cookies.set("adh_session", cookie_a)
            client_b_on.cookies.set("adh_session", cookie_b)
            headers_a = {"X-CSRF-Token": csrf_a}
            headers_b = {"X-CSRF-Token": csrf_b}

            r_doc_off_d = await client_a_on.post(
                f"/api/v1/consultations/{cons_id}/llm-draft", headers=headers_a
            )
            assert r_doc_off_d.status_code == 409
            assert r_doc_off_d.json()["error"]["code"] == "FEATURE_DISABLED"

            r_doc_off_s = await client_a_on.post(
                f"/api/v1/patients/{pat_plan_id}/llm-summary", headers=headers_a
            )
            assert r_doc_off_s.status_code == 409
            assert r_doc_off_s.json()["error"]["code"] == "FEATURE_DISABLED"

            enable_payload: dict[str, object] = {"llm_enabled": True}
            DoctorSettingsUpdateRequest.model_validate(enable_payload)
            r_en_a = await client_a_on.patch(
                "/api/v1/doctor/settings", json=enable_payload, headers=headers_a
            )
            assert r_en_a.status_code == 200
            r_en_b = await client_b_on.patch(
                "/api/v1/doctor/settings", json=enable_payload, headers=headers_b
            )
            assert r_en_b.status_code == 200

            # До подтверждения согласий (статус invited) генерация LLM-артефактов запрещена (409)
            r_inv_draft = await client_a_on.post(
                f"/api/v1/consultations/{cons1.consultation_id}/llm-draft", headers=headers_a
            )
            assert r_inv_draft.status_code == 409
            assert r_inv_draft.json()["error"]["code"] == "CONSENT_REQUIRED"

            r_inv_summary = await client_a_on.post(
                f"/api/v1/patients/{pat_plan_id}/llm-summary", headers=headers_a
            )
            assert r_inv_summary.status_code == 409
            assert r_inv_summary.json()["error"]["code"] == "CONSENT_REQUIRED"

            # Активация пациентов по одноразовым ссылкам и подтверждение двух согласий
            raw_plain_inv = plain_invite_url.split("start=", 1)[1]
            await consume_invite(
                uow_factory, clock, raw_token=raw_plain_inv, telegram_user_id=88001121
            )
            await record_consents(
                uow_factory,
                clock,
                patient_id=pat_plain_id,
                reminders_accepted=True,
                doctor_sharing_accepted=True,
                dispatcher=dispatcher,
            )
            raw_inv = reissued_invite_url.split("start=", 1)[1]
            await consume_invite(uow_factory, clock, raw_token=raw_inv, telegram_user_id=88001122)
            await record_consents(
                uow_factory,
                clock,
                patient_id=pat_plan_id,
                reminders_accepted=True,
                doctor_sharing_accepted=True,
                dispatcher=dispatcher,
            )

            r_draft = await client_a_on.post(
                f"/api/v1/consultations/{cons1.consultation_id}/llm-draft", headers=headers_a
            )
            assert r_draft.status_code == 202
            draft_body = r_draft.json()
            assert draft_body["status"] == "pending"
            draft_id = LlmArtifactId(UUID(draft_body["artifact_id"]))

            r_closed_draft = await client_a_on.post(
                f"/api/v1/consultations/{cons_id}/llm-draft", headers=headers_a
            )
            assert r_closed_draft.status_code == 409
            assert r_closed_draft.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            r_summary = await client_a_on.post(
                f"/api/v1/patients/{pat_plan_id}/llm-summary", headers=headers_a
            )
            assert r_summary.status_code == 202
            summary_body = r_summary.json()
            assert summary_body["status"] == "pending"
            summary_id = LlmArtifactId(UUID(summary_body["artifact_id"]))

            r_art_d = await client_a_on.get(f"/api/v1/llm-artifacts/{draft_id}")
            assert r_art_d.status_code == 200
            assert r_art_d.json()["role"] == "L3_draft"
            assert r_art_d.json()["status"] == "pending"

            r_art_s = await client_a_on.get(f"/api/v1/llm-artifacts/{summary_id}")
            assert r_art_s.status_code == 200
            assert r_art_s.json()["role"] == "L4_summary"
            assert r_art_s.json()["status"] == "pending"

            r_cons_with_draft = await client_a_on.get(
                f"/api/v1/consultations/{cons1.consultation_id}"
            )
            assert r_cons_with_draft.status_code == 200
            assert r_cons_with_draft.json()["latest_draft"] is not None
            assert r_cons_with_draft.json()["latest_draft"]["id"] == str(draft_id)

            assert (
                await _count_audit(uow_factory, action="request_llm_draft", doctor_id=doc_a.id) == 1
            )
            assert (
                await _count_audit(uow_factory, action="request_llm_summary", doctor_id=doc_a.id)
                == 1
            )
            assert dispatcher.enqueued_llm_artifacts == [draft_id, summary_id]

            # Расширенная карточка пациента, журнал приёмов за 14 дней, PATCH и завершение плана
            await materialize_all(uow_factory, clock, horizon_days=2, dispatcher=dispatcher)

            r_detail_enriched = await client_a_on.get(f"/api/v1/patients/{pat_plan_id}")
            assert r_detail_enriched.status_code == 200
            det_json = r_detail_enriched.json()
            assert det_json["patient"]["telegram_connected"] is True
            assert "telegram_user_id" not in det_json["patient"]
            assert len(det_json["recent_checkins"]) == 1
            chk_brief = det_json["recent_checkins"][0]
            assert chk_brief["checkin_title"] != ""
            assert len(chk_brief["answers"]) >= 1
            assert {"question_id", "question_text", "answer_label"}.issubset(
                chk_brief["answers"][0].keys()
            )
            dose_entries = det_json["dose_log"]
            assert any(e["status"] == "taken" and e["skip_reason"] is None for e in dose_entries)
            assert any(
                e["status"] == "skipped" and e["skip_reason"] == "side_effect" for e in dose_entries
            )

            # PATCH /patients/{id}: тихие часы -> сдвиг на месте, часовой пояс -> перематериализация
            async with uow_factory() as uow:
                before_occs = (
                    await uow.session.scalars(
                        select(ReminderOccurrence).where(
                            ReminderOccurrence.patient_id == pat_plan_id,
                            ReminderOccurrence.status == "scheduled",
                            ReminderOccurrence.attempt == 0,
                        )
                    )
                ).all()
                assert len(before_occs) >= 1
                before_due = {o.id: o.due_at for o in before_occs}

            qh_patch: dict[str, object] = {
                "display_name": "Егорова М.В. (обн.)",
                "quiet_hours": {"start": "22:00", "end": "21:30"},
            }
            UpdatePatientRequest.model_validate(qh_patch)
            r_patch_qh = await client_a_on.patch(
                f"/api/v1/patients/{pat_plan_id}", json=qh_patch, headers=headers_a
            )
            assert r_patch_qh.status_code == 200
            assert r_patch_qh.json()["display_name"] == "Егорова М.В. (обн.)"
            assert r_patch_qh.json()["quiet_hours"] == {"start": "22:00", "end": "21:30"}
            assert (
                await _count_audit(
                    uow_factory,
                    action="update_patient",
                    doctor_id=doc_a.id,
                    entity_id=pat_plan_id,
                )
                == 1
            )
            async with uow_factory() as uow:
                after_qh_occs = (
                    await uow.session.scalars(
                        select(ReminderOccurrence).where(
                            ReminderOccurrence.patient_id == pat_plan_id,
                            ReminderOccurrence.status == "scheduled",
                            ReminderOccurrence.attempt == 0,
                        )
                    )
                ).all()
                assert {o.id: o.due_at for o in after_qh_occs} == before_due

            tz_patch: dict[str, object] = {"timezone": "Asia/Vladivostok", "quiet_hours": None}
            UpdatePatientRequest.model_validate(tz_patch)
            r_patch_tz = await client_a_on.patch(
                f"/api/v1/patients/{pat_plan_id}", json=tz_patch, headers=headers_a
            )
            assert r_patch_tz.status_code == 200
            assert r_patch_tz.json()["timezone"] == "Asia/Vladivostok"
            assert r_patch_tz.json()["quiet_hours"] is None

            # Фильтрация GET /consultations по ?patient_id=
            r_cons_filtered = await client_a_on.get(
                "/api/v1/consultations", params={"patient_id": str(pat_plain_id)}
            )
            assert r_cons_filtered.status_code == 200
            filtered_items = r_cons_filtered.json()["items"]
            assert len(filtered_items) == 1
            assert filtered_items[0]["id"] == str(cons1.consultation_id)

            # POST /patients/{id}/consultations (инициатива врача) и linked_consultation_id
            doc_cons_payload: dict[str, object] = {
                "body": "Напишите мне, если самочувствие ухудшится.",
                "escalation_id": str(esc2.escalation_id),
            }
            CreateDoctorConsultationRequest.model_validate(doc_cons_payload)
            r_doc_cons = await client_a_on.post(
                f"/api/v1/patients/{pat_plan_id}/consultations",
                json=doc_cons_payload,
                headers=headers_a,
            )
            assert r_doc_cons.status_code == 201
            doc_cons = r_doc_cons.json()["consultation"]
            assert doc_cons["status"] == "answered"
            assert doc_cons["source"] == "button"
            assert (
                await _count_audit(
                    uow_factory,
                    action="open_consultation",
                    doctor_id=doc_a.id,
                    entity_id=UUID(doc_cons["id"]),
                )
                == 1
            )

            r_esc_linked = await client_a_on.get("/api/v1/escalations", params={"status": "open"})
            assert r_esc_linked.status_code == 200
            esc_items = [
                i for i in r_esc_linked.json()["items"] if i["id"] == str(esc2.escalation_id)
            ]
            assert len(esc_items) == 1
            assert esc_items[0]["linked_consultation_id"] == doc_cons["id"]

            # POST /patients/{id}/plan/complete, идемпотентный повтор и завершённый план в карточке
            r_complete = await client_a_on.post(
                f"/api/v1/patients/{pat_plan_id}/plan/complete", headers=headers_a
            )
            assert r_complete.status_code == 200
            assert r_complete.json()["status"] == "completed"
            assert r_complete.json()["cancelled_occurrences"] >= 1
            assert await _count_audit(uow_factory, action="complete_plan", doctor_id=doc_a.id) == 1

            r_complete_replay = await client_a_on.post(
                f"/api/v1/patients/{pat_plan_id}/plan/complete", headers=headers_a
            )
            assert r_complete_replay.status_code == 200
            assert r_complete_replay.json() == {
                "status": "completed",
                "cancelled_occurrences": 0,
            }

            r_detail_completed = await client_a_on.get(f"/api/v1/patients/{pat_plan_id}")
            assert r_detail_completed.status_code == 200
            assert r_detail_completed.json()["active_plan"] is not None
            assert r_detail_completed.json()["active_plan"]["status"] == "completed"
            async with uow_factory() as uow:
                plan_done_outbox = await uow.session.scalar(
                    select(func.count(Outbox.id)).where(
                        Outbox.recipient_id == pat_plan_id,
                        Outbox.dedup_key.startswith("plan_complete:"),
                    )
                )
                assert plan_done_outbox == 1

            # Межврачебная изоляция (IDOR -> 404 NOT_FOUND и ноль записей аудита)
            idor_requests: list[tuple[str, str, dict[str, object] | None]] = [
                ("GET", f"/api/v1/patients/{pat_plan_id}", None),
                ("PATCH", f"/api/v1/patients/{pat_plan_id}", {"display_name": "Чужой"}),
                ("POST", f"/api/v1/patients/{pat_plan_id}/plan/complete", None),
                ("POST", f"/api/v1/patients/{pat_plan_id}/consultations", {"body": "Чужой"}),
                ("POST", f"/api/v1/patients/{pat_plan_id}/invites", None),
                ("GET", f"/api/v1/patients/{pat_plan_id}/triage", None),
                ("GET", f"/api/v1/patients/{pat_plan_id}/metrics", None),
                ("GET", f"/api/v1/consultations/{cons_id}", None),
                ("POST", f"/api/v1/consultations/{cons_id}/messages", {"body": "Чужой ответ"}),
                ("POST", f"/api/v1/consultations/{cons_id}/close", {"outcome": "remote_resolved"}),
                ("POST", f"/api/v1/escalations/{esc2.escalation_id}/ack", None),
                ("POST", f"/api/v1/escalations/{esc2.escalation_id}/close", None),
                ("POST", f"/api/v1/consultations/{cons_id}/llm-draft", None),
                ("POST", f"/api/v1/patients/{pat_plan_id}/llm-summary", None),
                ("GET", f"/api/v1/llm-artifacts/{draft_id}", None),
            ]
            for method, path, payload in idor_requests:
                req_headers = headers_b if method in ("POST", "PATCH") else None
                resp = await client_b_on.request(method, path, json=payload, headers=req_headers)
                assert resp.status_code == 404, (
                    f"Expected 404 for {method} {path}, got {resp.status_code}"
                )
                assert resp.json()["error"]["code"] == "NOT_FOUND"

            for audited_action in (
                "view_patient",
                "update_patient",
                "complete_plan",
                "open_consultation",
                "view_consultation",
                "request_llm_draft",
                "request_llm_summary",
            ):
                assert (
                    await _count_audit(uow_factory, action=audited_action, doctor_id=doc_b.id) == 0
                )
    finally:
        await redis_client.aclose()
