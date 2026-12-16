from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.postgres import PostgresContainer

from application.uow import UnitOfWorkFactory
from infrastructure.db.models import (
    AdherenceEvent,
    Consent,
    Consultation,
    ConsultationAttachment,
    ConsultationMessage,
    Doctor,
    DoctorAudit,
    DoctorSession,
    Escalation,
    InboundDedup,
    Invite,
    LlmArtifact,
    MetricDef,
    MetricEntry,
    Outbox,
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ProtocolTemplate,
    ReminderOccurrence,
    TriageRule,
    TriageSession,
)
from infrastructure.db.session import create_engine, create_session_factory

PROJECT_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_TABLES: frozenset[str] = frozenset(
    {
        "doctor",
        "doctor_session",
        "patient",
        "invite",
        "consent",
        "protocol_template",
        "plan",
        "plan_version",
        "plan_item",
        "checkin_def",
        "metric_def",
        "triage_rule",
        "reminder_occurrence",
        "adherence_event",
        "checkin_response",
        "metric_entry",
        "triage_session",
        "escalation",
        "consultation",
        "consultation_message",
        "consultation_attachment",
        "llm_artifact",
        "outbox",
        "dialog_state",
        "inbound_dedup",
        "event_log",
        "doctor_audit",
    }
)

EXPECTED_CUSTOM_INDEXES: frozenset[str] = frozenset(
    {
        "uq_plan_one_active_per_patient",
        "ix_reminder_occurrence_sweeper",
        "ix_reminder_occurrence_window",
        "ix_reminder_occurrence_patient_due",
        "ix_outbox_sweeper",
        "ix_consultation_doctor_status",
        "ix_escalation_doctor_status",
        "ix_event_log_pseudo_at",
        "ix_patient_doctor_status",
    }
)


@dataclass(frozen=True, slots=True)
class SeededContext:
    doctor_id: UUID
    patient_id: UUID
    plan_id: UUID
    plan_version_id: UUID
    plan_item_id: UUID
    metric_def_id: UUID
    occurrence_id: UUID
    consultation_id: UUID
    now: datetime


def _make_alembic_config(async_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", async_url)
    return cfg


@pytest.fixture(scope="module")
def postgres_async_url() -> Iterator[str]:
    with PostgresContainer("postgres:16.4-alpine") as pg:
        url = pg.get_connection_url(driver="asyncpg")
        alembic_cfg = _make_alembic_config(url)
        command.upgrade(alembic_cfg, "head")
        yield url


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


async def _seed_base_graph(uow_factory: UnitOfWorkFactory) -> SeededContext:
    now = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
    doctor_id = uuid4()
    patient_id = uuid4()
    plan_id = uuid4()
    plan_version_id = uuid4()
    plan_item_id = uuid4()
    metric_def_id = uuid4()
    occurrence_id = uuid4()
    consultation_id = uuid4()

    async with uow_factory() as uow:
        uow.session.add(
            Doctor(
                id=doctor_id,
                name="Synthetic Doctor",
                email=f"doc-{doctor_id.hex[:8]}@example.test",
                password_hash="argon2id$synthetic",
                created_at=now,
            )
        )
        await uow.flush()
        uow.session.add(
            Patient(
                id=patient_id,
                doctor_id=doctor_id,
                pseudo_id=uuid4(),
                display_name="Synthetic Patient",
                status="active",
                created_at=now,
            )
        )
        await uow.flush()
        uow.session.add(
            Plan(
                id=plan_id,
                patient_id=patient_id,
                status="active",
                current_version_id=plan_version_id,
                created_at=now,
                updated_at=now,
            )
        )
        await uow.flush()
        uow.session.add(
            PlanVersion(
                id=plan_version_id,
                plan_id=plan_id,
                number=1,
                author_doctor_id=doctor_id,
                change_note="Initial synthetic plan",
                created_at=now,
            )
        )
        await uow.flush()
        uow.session.add(
            PlanItem(
                id=plan_item_id,
                plan_version_id=plan_version_id,
                kind="medication",
                title="Synthetic Item",
                instructions="Follow plan instructions",
                schedule={"times": ["09:00"], "days_of_week": [1, 2, 3, 4, 5, 6, 7]},
                window_minutes=60,
                remind_policy={"repeat_count": 1, "repeat_every_min": 15},
                escalation_policy={"consecutive_misses": 3},
            )
        )
        uow.session.add(
            MetricDef(
                id=metric_def_id,
                plan_version_id=plan_version_id,
                key="body_temp",
                title="Temperature",
                unit="C",
                min_value=34.0,
                max_value=42.5,
            )
        )
        uow.session.add(
            Consultation(
                id=consultation_id,
                patient_id=patient_id,
                doctor_id=doctor_id,
                status="queued",
                source="button",
                created_at=now,
            )
        )
        await uow.flush()
        uow.session.add(
            ReminderOccurrence(
                id=occurrence_id,
                plan_item_id=plan_item_id,
                patient_id=patient_id,
                due_at=now,
                next_send_at=now,
                window_end=now + timedelta(minutes=60),
                status="scheduled",
            )
        )
        await uow.commit()

    return SeededContext(
        doctor_id=doctor_id,
        patient_id=patient_id,
        plan_id=plan_id,
        plan_version_id=plan_version_id,
        plan_item_id=plan_item_id,
        metric_def_id=metric_def_id,
        occurrence_id=occurrence_id,
        consultation_id=consultation_id,
        now=now,
    )


async def test_all_27_tables_and_indexes_exist_when_migration_applied(
    db_engine: AsyncEngine,
) -> None:
    async with db_engine.connect() as conn:
        table_rows = await conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        tables = {row[0] for row in table_rows} - {"alembic_version"}

        index_rows = await conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        )
        indexes = {row[0] for row in index_rows}

    assert tables == EXPECTED_TABLES
    assert EXPECTED_CUSTOM_INDEXES.issubset(indexes)


async def test_doctor_and_session_uniqueness_when_duplicates_inserted(
    uow_factory: UnitOfWorkFactory,
) -> None:
    now = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
    doc_a = uuid4()
    doc_b = uuid4()
    shared_email = f"dup-{doc_a.hex[:8]}@example.test"
    shared_chat = 900_000_000 + int(doc_a.int % 1_000_000)

    async with uow_factory() as uow:
        uow.session.add(
            Doctor(
                id=doc_a,
                name="Doctor A",
                email=shared_email,
                password_hash="argon2id$a",
                telegram_chat_id=shared_chat,
                created_at=now,
            )
        )
        uow.session.add(
            Doctor(
                id=doc_b,
                name="Doctor B",
                email=f"other-{doc_b.hex[:8]}@example.test",
                password_hash="argon2id$b",
                telegram_chat_id=None,
                created_at=now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Doctor(
                    id=uuid4(),
                    name="Doctor Dup Email",
                    email=shared_email,
                    password_hash="argon2id$c",
                    created_at=now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Doctor(
                    id=uuid4(),
                    name="Doctor Dup Chat",
                    email=f"chat-{uuid4().hex[:8]}@example.test",
                    password_hash="argon2id$d",
                    telegram_chat_id=shared_chat,
                    created_at=now,
                )
            )
            await uow.commit()

    token_hash = uuid4().hex + uuid4().hex
    async with uow_factory() as uow:
        uow.session.add(
            DoctorSession(
                id=uuid4(),
                doctor_id=doc_a,
                token_hash=token_hash,
                csrf_token=uuid4().hex,
                expires_at=now + timedelta(hours=24),
                created_at=now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                DoctorSession(
                    id=uuid4(),
                    doctor_id=doc_a,
                    token_hash=token_hash,
                    csrf_token=uuid4().hex,
                    expires_at=now + timedelta(hours=24),
                    created_at=now,
                )
            )
            await uow.commit()


async def test_patient_invite_consent_constraints_when_invalid_or_duplicate(
    uow_factory: UnitOfWorkFactory,
) -> None:
    ctx = await _seed_base_graph(uow_factory)
    tg_id = 800_000_000 + int(uuid4().int % 1_000_000)
    pseudo = uuid4()

    async with uow_factory() as uow:
        uow.session.add(
            Patient(
                id=uuid4(),
                doctor_id=ctx.doctor_id,
                pseudo_id=pseudo,
                display_name="Patient One",
                telegram_user_id=tg_id,
                status="invited",
                created_at=ctx.now,
            )
        )
        uow.session.add(
            Patient(
                id=uuid4(),
                doctor_id=ctx.doctor_id,
                pseudo_id=uuid4(),
                display_name="Deleted Patient",
                telegram_user_id=None,
                status="withdrawn",
                created_at=ctx.now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Patient(
                    id=uuid4(),
                    doctor_id=ctx.doctor_id,
                    pseudo_id=uuid4(),
                    display_name="Bad Status",
                    status="unknown_status",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Patient(
                    id=uuid4(),
                    doctor_id=ctx.doctor_id,
                    pseudo_id=pseudo,
                    display_name="Dup Pseudo",
                    status="invited",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Patient(
                    id=uuid4(),
                    doctor_id=ctx.doctor_id,
                    pseudo_id=uuid4(),
                    display_name="Dup Telegram",
                    telegram_user_id=tg_id,
                    status="invited",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    invite_hash = uuid4().hex + uuid4().hex
    async with uow_factory() as uow:
        uow.session.add(
            Invite(
                id=uuid4(),
                patient_id=ctx.patient_id,
                token_hash=invite_hash,
                expires_at=ctx.now + timedelta(hours=72),
                created_at=ctx.now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Invite(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    token_hash=invite_hash,
                    expires_at=ctx.now + timedelta(hours=72),
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Consent(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    version="1.0",
                    scope="marketing",
                    given_at=ctx.now,
                )
            )
            await uow.commit()


async def test_one_active_plan_per_patient_when_second_active_inserted(
    uow_factory: UnitOfWorkFactory,
) -> None:
    ctx = await _seed_base_graph(uow_factory)

    async with uow_factory() as uow:
        uow.session.add(
            Plan(
                id=uuid4(),
                patient_id=ctx.patient_id,
                status="paused",
                created_at=ctx.now,
                updated_at=ctx.now,
            )
        )
        uow.session.add(
            Plan(
                id=uuid4(),
                patient_id=ctx.patient_id,
                status="completed",
                created_at=ctx.now,
                updated_at=ctx.now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Plan(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    status="active",
                    created_at=ctx.now,
                    updated_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Plan(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    status="draft",
                    created_at=ctx.now,
                    updated_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Plan(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    status="paused",
                    current_version_id=uuid4(),
                    created_at=ctx.now,
                    updated_at=ctx.now,
                )
            )
            await uow.commit()


async def test_protocol_plan_version_item_metric_triage_constraints(
    uow_factory: UnitOfWorkFactory,
) -> None:
    ctx = await _seed_base_graph(uow_factory)
    slug = f"proto_{uuid4().hex[:8]}"

    async with uow_factory() as uow:
        uow.session.add(
            ProtocolTemplate(
                id=uuid4(),
                doctor_id=ctx.doctor_id,
                slug=slug,
                title="Synthetic Protocol",
                specialty="therapy",
                version="1.0.0",
                body={"slug": slug},
                created_at=ctx.now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ProtocolTemplate(
                    id=uuid4(),
                    doctor_id=ctx.doctor_id,
                    slug=slug,
                    title="Dup Protocol",
                    specialty="therapy",
                    version="1.0.0",
                    body={"slug": slug},
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                PlanVersion(
                    id=uuid4(),
                    plan_id=ctx.plan_id,
                    number=1,
                    author_doctor_id=ctx.doctor_id,
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                PlanVersion(
                    id=uuid4(),
                    plan_id=ctx.plan_id,
                    number=0,
                    author_doctor_id=ctx.doctor_id,
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                PlanVersion(
                    id=uuid4(),
                    plan_id=ctx.plan_id,
                    number=2,
                    author_doctor_id=ctx.doctor_id,
                    triage_default_level="invalid_level",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                PlanItem(
                    id=uuid4(),
                    plan_version_id=ctx.plan_version_id,
                    kind="medication",
                    title="Zero window",
                    instructions="Invalid",
                    schedule={"times": ["09:00"]},
                    window_minutes=0,
                    remind_policy={},
                    escalation_policy={},
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                PlanItem(
                    id=uuid4(),
                    plan_version_id=ctx.plan_version_id,
                    kind="invalid_kind",
                    title="Bad kind",
                    instructions="Invalid",
                    schedule={"times": ["09:00"]},
                    window_minutes=30,
                    remind_policy={},
                    escalation_policy={},
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                MetricDef(
                    id=uuid4(),
                    plan_version_id=ctx.plan_version_id,
                    key="body_temp",
                    title="Dup key",
                    unit="C",
                    min_value=35.0,
                    max_value=42.0,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                MetricDef(
                    id=uuid4(),
                    plan_version_id=ctx.plan_version_id,
                    key="inverted_range",
                    title="Bad bounds",
                    unit="mmHg",
                    min_value=120.0,
                    max_value=120.0,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                TriageRule(
                    id=uuid4(),
                    plan_version_id=ctx.plan_version_id,
                    rule_code="invalid_level_code",
                    priority=10,
                    condition={"op": "=="},
                    level="critical",
                    message_key="ok_default",
                    is_red_flag=False,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                TriageRule(
                    id=uuid4(),
                    plan_version_id=ctx.plan_version_id,
                    rule_code="rf_bad_level",
                    priority=100,
                    condition={"op": "=="},
                    level="contact_doctor",
                    message_key="urgent_default",
                    is_red_flag=True,
                )
            )
            await uow.commit()

    async with uow_factory() as uow:
        uow.session.add(
            TriageRule(
                id=uuid4(),
                plan_version_id=ctx.plan_version_id,
                rule_code="rf_valid",
                priority=100,
                condition={"op": "=="},
                level="urgent",
                message_key="urgent_default",
                is_red_flag=True,
            )
        )
        await uow.commit()


async def test_occurrence_adherence_metric_triage_escalation_constraints(
    uow_factory: UnitOfWorkFactory,
) -> None:
    ctx = await _seed_base_graph(uow_factory)

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ReminderOccurrence(
                    id=uuid4(),
                    plan_item_id=ctx.plan_item_id,
                    patient_id=ctx.patient_id,
                    due_at=ctx.now,
                    next_send_at=ctx.now,
                    window_end=ctx.now + timedelta(minutes=60),
                    status="scheduled",
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ReminderOccurrence(
                    id=uuid4(),
                    plan_item_id=ctx.plan_item_id,
                    patient_id=ctx.patient_id,
                    due_at=ctx.now + timedelta(hours=2),
                    next_send_at=ctx.now + timedelta(hours=2),
                    window_end=ctx.now + timedelta(hours=2),
                    status="scheduled",
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ReminderOccurrence(
                    id=uuid4(),
                    plan_item_id=ctx.plan_item_id,
                    patient_id=ctx.patient_id,
                    due_at=ctx.now + timedelta(hours=3),
                    next_send_at=ctx.now + timedelta(hours=3),
                    window_end=ctx.now + timedelta(hours=4),
                    status="unknown_status",
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ReminderOccurrence(
                    id=uuid4(),
                    plan_item_id=ctx.plan_item_id,
                    patient_id=ctx.patient_id,
                    due_at=ctx.now + timedelta(hours=4),
                    next_send_at=ctx.now + timedelta(hours=4),
                    window_end=ctx.now + timedelta(hours=5),
                    status="scheduled",
                    attempt=-1,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ReminderOccurrence(
                    id=uuid4(),
                    plan_item_id=ctx.plan_item_id,
                    patient_id=ctx.patient_id,
                    due_at=ctx.now + timedelta(hours=5),
                    next_send_at=ctx.now + timedelta(hours=5),
                    window_end=ctx.now + timedelta(hours=6),
                    status="scheduled",
                    snooze_count=-1,
                )
            )
            await uow.commit()

    idem_key = f"occ:{ctx.occurrence_id}:terminal"
    async with uow_factory() as uow:
        uow.session.add(
            AdherenceEvent(
                id=uuid4(),
                occurrence_id=ctx.occurrence_id,
                patient_id=ctx.patient_id,
                action="taken",
                idempotency_key=idem_key,
                source="telegram_callback",
                at=ctx.now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                AdherenceEvent(
                    id=uuid4(),
                    occurrence_id=ctx.occurrence_id,
                    patient_id=ctx.patient_id,
                    action="skipped",
                    idempotency_key=idem_key,
                    source="telegram_callback",
                    at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                AdherenceEvent(
                    id=uuid4(),
                    occurrence_id=ctx.occurrence_id,
                    patient_id=ctx.patient_id,
                    action="invalid_action",
                    idempotency_key=f"occ:{ctx.occurrence_id}:bad_action",
                    source="telegram_callback",
                    at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                AdherenceEvent(
                    id=uuid4(),
                    occurrence_id=ctx.occurrence_id,
                    patient_id=ctx.patient_id,
                    action="snoozed",
                    idempotency_key=f"occ:{ctx.occurrence_id}:bad_source",
                    source="manual_edit",
                    at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                MetricEntry(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    metric_def_id=ctx.metric_def_id,
                    metric_key="body_temp",
                    value=36.6,
                    measured_at=ctx.now,
                    source="unknown_source",
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                TriageSession(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    plan_version_id=ctx.plan_version_id,
                    trigger="invalid_trigger",
                    inputs={},
                    level="ok",
                    rule_ids=[],
                    reason="default",
                    message_key="ok_default",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                TriageSession(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    plan_version_id=ctx.plan_version_id,
                    trigger="checkin",
                    inputs={},
                    level="invalid_level",
                    rule_ids=[],
                    reason="default",
                    message_key="ok_default",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    dedup = f"esc:{ctx.patient_id}:red_flag:1"
    async with uow_factory() as uow:
        uow.session.add(
            Escalation(
                id=uuid4(),
                patient_id=ctx.patient_id,
                doctor_id=ctx.doctor_id,
                reason="red_flag",
                level="urgent",
                context={},
                dedup_key=dedup,
                created_at=ctx.now,
            )
        )
        uow.session.add(
            Escalation(
                id=uuid4(),
                patient_id=ctx.patient_id,
                doctor_id=ctx.doctor_id,
                reason="miss_streak",
                level="contact_doctor",
                context={},
                dedup_key=None,
                created_at=ctx.now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Escalation(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    doctor_id=ctx.doctor_id,
                    reason="red_flag",
                    level="urgent",
                    context={},
                    dedup_key=dedup,
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Escalation(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    doctor_id=ctx.doctor_id,
                    reason="bad_reason",
                    level="urgent",
                    context={},
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Escalation(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    doctor_id=ctx.doctor_id,
                    reason="red_flag",
                    level="urgent",
                    context={},
                    status="invalid_status",
                    created_at=ctx.now,
                )
            )
            await uow.commit()


async def test_consultation_attachment_llm_outbox_dedup_audit_constraints(
    uow_factory: UnitOfWorkFactory,
) -> None:
    ctx = await _seed_base_graph(uow_factory)

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Consultation(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    doctor_id=ctx.doctor_id,
                    status="closed",
                    source="button",
                    outcome="invalid_outcome",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Consultation(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    doctor_id=ctx.doctor_id,
                    status="invalid_status",
                    source="button",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Consultation(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    doctor_id=ctx.doctor_id,
                    status="queued",
                    source="invalid_source",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ConsultationMessage(
                    id=uuid4(),
                    consultation_id=ctx.consultation_id,
                    author="admin",
                    body="Invalid author",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    msg_id = uuid4()
    att_id = uuid4()
    async with uow_factory() as uow:
        uow.session.add(
            ConsultationMessage(
                id=msg_id,
                consultation_id=ctx.consultation_id,
                author="patient",
                body="Synthetic message",
                created_at=ctx.now,
            )
        )
        await uow.flush()
        uow.session.add(
            ConsultationAttachment(
                id=att_id,
                message_id=msg_id,
                storage_key=f"{att_id.hex}.jpg",
                mime_type="image/jpeg",
                size_bytes=1024,
                created_at=ctx.now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ConsultationAttachment(
                    id=uuid4(),
                    message_id=msg_id,
                    storage_key="bad.exe",
                    mime_type="application/octet-stream",
                    size_bytes=100,
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ConsultationAttachment(
                    id=uuid4(),
                    message_id=msg_id,
                    storage_key="too-big.png",
                    mime_type="image/png",
                    size_bytes=5_242_881,
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                ConsultationAttachment(
                    id=uuid4(),
                    message_id=msg_id,
                    storage_key="empty.webp",
                    mime_type="image/webp",
                    size_bytes=0,
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    async with uow_factory() as uow:
        uow.session.add(
            ConsultationAttachment(
                id=uuid4(),
                message_id=msg_id,
                storage_key="max-allowed.webp",
                mime_type="image/webp",
                size_bytes=5_242_880,
                created_at=ctx.now,
            )
        )
        await uow.commit()

    async with uow_factory() as uow:
        await uow.session.execute(
            delete(ConsultationMessage).where(ConsultationMessage.id == msg_id)
        )
        await uow.commit()

    async with uow_factory() as uow:
        remaining = await uow.session.scalar(
            select(ConsultationAttachment.id).where(ConsultationAttachment.id == att_id)
        )
    assert remaining is None

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                LlmArtifact(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    doctor_id=ctx.doctor_id,
                    role="L1_forbidden",
                    status="pending",
                    prompt_version="v1",
                    provider="fake",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                LlmArtifact(
                    id=uuid4(),
                    patient_id=ctx.patient_id,
                    doctor_id=ctx.doctor_id,
                    role="L3_draft",
                    status="invalid_status",
                    prompt_version="v1",
                    provider="fake",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    outbox_key = f"rem:{ctx.occurrence_id}:att:1"
    async with uow_factory() as uow:
        uow.session.add(
            Outbox(
                id=uuid4(),
                recipient_type="patient",
                recipient_id=ctx.patient_id,
                payload={"text": "Synthetic"},
                next_attempt_at=ctx.now,
                dedup_key=outbox_key,
                created_at=ctx.now,
            )
        )
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Outbox(
                    id=uuid4(),
                    recipient_type="patient",
                    recipient_id=ctx.patient_id,
                    payload={"text": "Duplicate"},
                    next_attempt_at=ctx.now,
                    dedup_key=outbox_key,
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Outbox(
                    id=uuid4(),
                    recipient_type="admin",
                    recipient_id=ctx.patient_id,
                    payload={},
                    next_attempt_at=ctx.now,
                    dedup_key=f"bad-recip:{uuid4().hex}",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Outbox(
                    id=uuid4(),
                    recipient_type="patient",
                    recipient_id=ctx.patient_id,
                    payload={},
                    status="invalid_status",
                    next_attempt_at=ctx.now,
                    dedup_key=f"bad-status:{uuid4().hex}",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Outbox(
                    id=uuid4(),
                    recipient_type="patient",
                    recipient_id=ctx.patient_id,
                    payload={},
                    attempts=-1,
                    next_attempt_at=ctx.now,
                    dedup_key=f"bad-att:{uuid4().hex}",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                Outbox(
                    id=uuid4(),
                    recipient_type="patient",
                    recipient_id=ctx.patient_id,
                    payload={},
                    max_attempts=0,
                    next_attempt_at=ctx.now,
                    dedup_key=f"bad-max:{uuid4().hex}",
                    created_at=ctx.now,
                )
            )
            await uow.commit()

    update_id = 77_000_001
    async with uow_factory() as uow:
        uow.session.add(InboundDedup(update_id=update_id, received_at=ctx.now))
        await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(InboundDedup(update_id=update_id, received_at=ctx.now))
            await uow.commit()

    with pytest.raises(IntegrityError):
        async with uow_factory() as uow:
            uow.session.add(
                DoctorAudit(
                    id=uuid4(),
                    doctor_id=ctx.doctor_id,
                    actor_kind="patient",
                    action="view",
                    entity="patient",
                    entity_id=ctx.patient_id,
                    at=ctx.now,
                )
            )
            await uow.commit()


async def test_uow_rolls_back_when_exception_occurs(uow_factory: UnitOfWorkFactory) -> None:
    now = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
    doc_id = uuid4()

    with pytest.raises(RuntimeError, match="boom"):
        async with uow_factory() as uow:
            uow.session.add(
                Doctor(
                    id=doc_id,
                    name="Rolled Back Doctor",
                    email=f"rb-{doc_id.hex[:8]}@example.test",
                    password_hash="argon2id$rb",
                    created_at=now,
                )
            )
            await uow.flush()
            raise RuntimeError("boom")

    async with uow_factory() as uow:
        stored = await uow.session.scalar(select(Doctor.id).where(Doctor.id == doc_id))
    assert stored is None


async def test_uow_guards_double_entry_and_rolls_back_post_commit_writes(
    uow_factory: UnitOfWorkFactory,
) -> None:
    now = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
    committed_id = uuid4()
    uncommitted_id = uuid4()

    uow = uow_factory()
    async with uow:
        with pytest.raises(RuntimeError, match="already active"):
            async with uow:
                pass

        uow.session.add(
            Doctor(
                id=committed_id,
                name="Committed Doctor",
                email=f"ok-{committed_id.hex[:8]}@example.test",
                password_hash="argon2id$ok",
                created_at=now,
            )
        )
        await uow.commit()

        uow.session.add(
            Doctor(
                id=uncommitted_id,
                name="Uncommitted Post-Commit Doctor",
                email=f"un-{uncommitted_id.hex[:8]}@example.test",
                password_hash="argon2id$un",
                created_at=now,
            )
        )
        await uow.flush()

    async with uow_factory() as check_uow:
        kept = await check_uow.session.scalar(select(Doctor.id).where(Doctor.id == committed_id))
        dropped = await check_uow.session.scalar(
            select(Doctor.id).where(Doctor.id == uncommitted_id)
        )
    assert kept == committed_id
    assert dropped is None


def test_migration_downgrade_and_reupgrade_succeeds_on_clean_postgres() -> None:
    with PostgresContainer("postgres:16.4-alpine") as pg:
        url = pg.get_connection_url(driver="asyncpg")
        alembic_cfg = _make_alembic_config(url)
        command.upgrade(alembic_cfg, "head")
        command.downgrade(alembic_cfg, "base")
        command.upgrade(alembic_cfg, "head")
