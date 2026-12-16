from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
import structlog
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.postgres import PostgresContainer

from application.audit import insert_outbox_in_tx
from application.escalations import create_escalation
from application.onboarding import (
    DELETED_PATIENT_DISPLAY_NAME,
    consume_invite,
    create_patient_and_invite,
    erase_patient_data_delete,
    record_consents,
    withdraw_consent_stop,
)
from application.outbox import deliver_outbox_item
from application.plans import CreatePlanVersionCommand, create_plan_version
from application.ports import OutboundMessage
from application.reminders import dispatch_due_reminder, materialize_all
from application.triage import handle_free_text, record_metric_and_triage, run_triage_and_route
from application.uow import UnitOfWorkFactory
from domain.escalation import EscalationReason
from domain.ids import CheckinDefId, DoctorId, OccurrenceId
from domain.protocol.schema import TriageLevel
from infrastructure.clock import MutableClock
from infrastructure.db.models import (
    CheckinDef,
    CheckinResponse,
    Consent,
    Consultation,
    ConsultationAttachment,
    ConsultationMessage,
    DialogState,
    Doctor,
    Escalation,
    EventLog,
    Invite,
    LlmArtifact,
    MetricEntry,
    Outbox,
    Patient,
    ReminderOccurrence,
    TriageSession,
)
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.logging import scrub_sensitive_fields
from infrastructure.protocol_files import load_protocol_file
from infrastructure.storage import AttachmentStorage
from infrastructure.telegram import FakeChannelAdapter

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROTOCOLS_DIR = PROJECT_ROOT / "protocols"

VALID_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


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


async def _create_doctor(uow_factory: UnitOfWorkFactory, clock: MutableClock) -> DoctorId:
    doctor_id = DoctorId(uuid4())
    async with uow_factory() as uow:
        uow.session.add(
            Doctor(
                id=doctor_id,
                name="Synthetic Privacy Doctor",
                email=f"priv-doc-{doctor_id.hex[:8]}@example.test",
                password_hash="argon2id$synthetic",
                telegram_chat_id=990000 + int(doctor_id.hex[:4], 16),
                is_active=True,
                created_at=clock.now(),
            )
        )
        await uow.commit()
    return doctor_id


async def test_stop_immediately_halts_reminders_and_outbox(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 6, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock)

    invited = await create_patient_and_invite(
        uow_factory,
        clock,
        doctor_id=doc_id,
        display_name="Stop Test Patient",
    )
    await consume_invite(
        uow_factory,
        clock,
        raw_token=invited.raw_token,
        telegram_user_id=500001,
    )
    await record_consents(
        uow_factory,
        clock,
        patient_id=invited.patient_id,
        reminders_accepted=True,
        doctor_sharing_accepted=True,
    )
    spec = load_protocol_file(PROTOCOLS_DIR / "post_op_recovery.yaml")
    await create_plan_version(
        uow_factory,
        clock,
        CreatePlanVersionCommand(doctor_id=doc_id, patient_id=invited.patient_id, spec=spec),
    )
    await materialize_all(uow_factory, clock, horizon_days=2)
    async with uow_factory() as uow:
        occ_row_id = await uow.session.scalar(
            select(ReminderOccurrence.id)
            .where(ReminderOccurrence.patient_id == invited.patient_id)
            .order_by(ReminderOccurrence.due_at.asc())
        )
        assert occ_row_id is not None
    occ_id = OccurrenceId(occ_row_id)

    async with uow_factory() as uow:
        box_id = await insert_outbox_in_tx(
            uow.session,
            recipient_type="patient",
            recipient_id=invited.patient_id,
            message=OutboundMessage(text="Pending before stop"),
            dedup_key=f"stop_box:{uuid4().hex}",
            now=clock.now(),
        )
        assert box_id is not None
        uow.session.add(
            DialogState(
                patient_id=invited.patient_id,
                flow="checkin",
                step="q1",
                data={"draft": "temp"},
                expires_at=clock.now() + timedelta(hours=1),
                updated_at=clock.now(),
            )
        )
        await uow.commit()

    stop_res = await withdraw_consent_stop(uow_factory, clock, patient_id=invited.patient_id)
    assert stop_res.cancelled_occurrences >= 1
    assert stop_res.cancelled_outbox >= 1

    async with uow_factory() as uow:
        patient = await uow.session.get(Patient, invited.patient_id)
        consents = (
            await uow.session.scalars(
                select(Consent).where(Consent.patient_id == invited.patient_id)
            )
        ).all()
        dialog = await uow.session.get(DialogState, invited.patient_id)
        assert patient is not None and patient.status == "withdrawn"
        assert len(consents) == 2 and all(c.withdrawn_at is not None for c in consents)
        assert dialog is None

    # Повторные материализация, отправка напоминания и доставка outbox не отправляют ничего
    mat_after = await materialize_all(uow_factory, clock, horizon_days=2)
    assert mat_after.created_occurrences == 0

    disp_after = await dispatch_due_reminder(uow_factory, clock, occ_id)
    assert disp_after.outcome == "skipped_inactive_or_terminal"

    channel = FakeChannelAdapter()
    deliv_after = await deliver_outbox_item(uow_factory, clock, channel, box_id)
    assert deliv_after.outcome == "already_processed"
    assert len(channel.sent) == 0


async def test_delete_executes_all_five_erasure_steps_and_removes_disk_file(
    uow_factory: UnitOfWorkFactory,
    tmp_path: Path,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 7, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path / "uploads")
    doc_id = await _create_doctor(uow_factory, clock)

    invited = await create_patient_and_invite(
        uow_factory,
        clock,
        doctor_id=doc_id,
        display_name="Erase Full Graph Patient",
        quiet_hours={"start": "22:00", "end": "07:00"},
    )
    await consume_invite(
        uow_factory,
        clock,
        raw_token=invited.raw_token,
        telegram_user_id=500002,
    )
    await record_consents(
        uow_factory,
        clock,
        patient_id=invited.patient_id,
        reminders_accepted=True,
        doctor_sharing_accepted=True,
    )
    spec = load_protocol_file(PROTOCOLS_DIR / "post_op_recovery.yaml")
    plan_res = await create_plan_version(
        uow_factory,
        clock,
        CreatePlanVersionCommand(doctor_id=doc_id, patient_id=invited.patient_id, spec=spec),
    )
    await materialize_all(uow_factory, clock, horizon_days=2)

    async with uow_factory() as uow:
        cdef = await uow.session.scalar(
            select(CheckinDef).where(CheckinDef.plan_version_id == plan_res.plan_version_id)
        )
        assert cdef is not None
        cdef_id = CheckinDefId(cdef.id)

    await run_triage_and_route(
        uow_factory,
        clock,
        patient_id=invited.patient_id,
        trigger="checkin",
        checkin_def_id=cdef_id,
        answers={
            "pain_0_10": 3,
            "body_temp": 36.7,
            "wound_state": "clean",
            "feeling": "good",
        },
    )
    await record_metric_and_triage(
        uow_factory,
        clock,
        patient_id=invited.patient_id,
        metric_key="body_temp",
        value=36.8,
    )
    await create_escalation(
        uow_factory,
        clock,
        patient_id=invited.patient_id,
        reason=EscalationReason.RED_FLAG,
        level=TriageLevel.URGENT,
        context={"detail": "sensitive_context"},
    )

    stored = storage.save(VALID_JPEG_BYTES, "image/jpeg")
    assert storage.exists(stored.storage_key)

    async with uow_factory() as uow:
        now = clock.now()
        cons_id = uuid4()
        msg_id = uuid4()
        uow.session.add(
            Consultation(
                id=cons_id,
                patient_id=invited.patient_id,
                doctor_id=doc_id,
                status="queued",
                source="button",
                created_at=now,
            )
        )
        await uow.flush()
        uow.session.add(
            ConsultationMessage(
                id=msg_id,
                consultation_id=cons_id,
                author="patient",
                body="Sensitive patient question text",
                created_at=now,
            )
        )
        await uow.flush()
        uow.session.add(
            ConsultationAttachment(
                id=uuid4(),
                message_id=msg_id,
                storage_key=stored.storage_key,
                mime_type=stored.mime_type,
                size_bytes=stored.size_bytes,
                created_at=now,
            )
        )
        uow.session.add(
            DialogState(
                patient_id=invited.patient_id,
                flow="ask",
                step="wait_text",
                data={"draft": "secret"},
                expires_at=now + timedelta(hours=1),
                updated_at=now,
            )
        )
        uow.session.add(
            LlmArtifact(
                id=uuid4(),
                patient_id=invited.patient_id,
                doctor_id=doc_id,
                consultation_id=cons_id,
                role="L3_draft",
                status="ready",
                content="Draft reply content",
                prompt_version="v1",
                provider="fake",
                created_at=now,
            )
        )
        await insert_outbox_in_tx(
            uow.session,
            recipient_type="patient",
            recipient_id=invited.patient_id,
            message=OutboundMessage(text="Sensitive outbox body"),
            dedup_key=f"del_box:{uuid4().hex}",
            now=now,
        )
        await uow.commit()

    del_res = await erase_patient_data_delete(
        uow_factory,
        clock,
        patient_id=invited.patient_id,
        storage=storage,
    )

    assert del_res.cancelled_occurrences >= 1
    assert del_res.cancelled_outbox >= 1
    assert del_res.deleted_attachment_records == 1
    assert del_res.deleted_attachment_files == 1
    assert del_res.failed_attachment_files == 0
    assert not storage.exists(stored.storage_key)

    async with uow_factory() as uow:
        patient = await uow.session.get(Patient, invited.patient_id)
        assert patient is not None
        assert patient.status == "withdrawn"
        assert patient.deleted_at is not None
        assert patient.display_name == DELETED_PATIENT_DISPLAY_NAME
        assert patient.telegram_user_id is None
        assert patient.quiet_hours is None

        consents = (
            await uow.session.scalars(
                select(Consent).where(Consent.patient_id == invited.patient_id)
            )
        ).all()
        assert all(c.withdrawn_at is not None for c in consents)

        occs = (
            await uow.session.scalars(
                select(ReminderOccurrence).where(
                    ReminderOccurrence.patient_id == invited.patient_id
                )
            )
        ).all()
        assert all(o.status == "cancelled" for o in occs)

        boxes = (
            await uow.session.scalars(
                select(Outbox).where(
                    Outbox.recipient_type == "patient",
                    Outbox.recipient_id == invited.patient_id,
                )
            )
        ).all()
        assert len(boxes) >= 1
        assert all(b.payload == {} for b in boxes)

        for model_cls in (Invite, DialogState, CheckinResponse, MetricEntry, LlmArtifact):
            cnt = await uow.session.scalar(
                select(func.count())
                .select_from(model_cls)
                .where(model_cls.patient_id == invited.patient_id)
            )
            assert cnt == 0

        cons_ids_q = select(Consultation.id).where(Consultation.patient_id == invited.patient_id)
        msg_cnt = await uow.session.scalar(
            select(func.count(ConsultationMessage.id)).where(
                ConsultationMessage.consultation_id.in_(cons_ids_q)
            )
        )
        att_cnt = await uow.session.scalar(
            select(func.count(ConsultationAttachment.id)).where(
                ConsultationAttachment.storage_key == stored.storage_key
            )
        )
        assert msg_cnt == 0
        assert att_cnt == 0

        triage_rows = (
            await uow.session.scalars(
                select(TriageSession).where(TriageSession.patient_id == invited.patient_id)
            )
        ).all()
        esc_rows = (
            await uow.session.scalars(
                select(Escalation).where(Escalation.patient_id == invited.patient_id)
            )
        ).all()
        assert len(triage_rows) >= 1 and all(r.inputs == {} for r in triage_rows)
        assert len(esc_rows) >= 1 and all(e.context == {} for e in esc_rows)

        event_cnt = await uow.session.scalar(
            select(func.count(EventLog.id)).where(
                EventLog.patient_pseudo_id == invited.patient_pseudo_id
            )
        )
        assert event_cnt is not None and event_cnt >= 3


async def test_zero_pii_and_texts_in_captured_logs_and_event_log(
    uow_factory: UnitOfWorkFactory,
) -> None:
    sentinel_name = "SENTINEL_PATIENT_NAME_991"
    sentinel_tg_id = 777123456
    sentinel_free_text = "SENTINEL_FREE_TEXT_SECRET можно увеличить дозу таблеток?"
    clock = MutableClock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock)

    with structlog.testing.capture_logs() as captured_logs:
        invited = await create_patient_and_invite(
            uow_factory,
            clock,
            doctor_id=doc_id,
            display_name=sentinel_name,
        )
        sentinel_token = invited.raw_token
        await consume_invite(
            uow_factory,
            clock,
            raw_token=sentinel_token,
            telegram_user_id=sentinel_tg_id,
        )
        await record_consents(
            uow_factory,
            clock,
            patient_id=invited.patient_id,
            reminders_accepted=True,
            doctor_sharing_accepted=True,
        )
        spec = load_protocol_file(PROTOCOLS_DIR / "post_op_recovery.yaml")
        plan_res = await create_plan_version(
            uow_factory,
            clock,
            CreatePlanVersionCommand(doctor_id=doc_id, patient_id=invited.patient_id, spec=spec),
        )
        channel = FakeChannelAdapter()
        for oid in plan_res.outbox_ids:
            await deliver_outbox_item(uow_factory, clock, channel, oid)

        ft_res = await handle_free_text(
            uow_factory,
            clock,
            patient_id=invited.patient_id,
            text=sentinel_free_text,
        )
        assert ft_res.outcome == "dose_refusal"

        await erase_patient_data_delete(uow_factory, clock, patient_id=invited.patient_id)

    scrubbed_logs = [scrub_sensitive_fields(None, "", dict(entry)) for entry in captured_logs]
    sentinels = (sentinel_name, str(sentinel_tg_id), sentinel_token, sentinel_free_text)

    for serialized_logs in (repr(captured_logs), repr(scrubbed_logs)):
        for sentinel in sentinels:
            assert sentinel not in serialized_logs

    async with uow_factory() as uow:
        events = (
            await uow.session.scalars(
                select(EventLog).where(EventLog.patient_pseudo_id == invited.patient_pseudo_id)
            )
        ).all()
        assert len(events) >= 4
        serialized_events = repr([e.payload for e in events])
        for sentinel in sentinels:
            assert sentinel not in serialized_events
