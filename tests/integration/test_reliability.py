from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from aiogram.types import Update
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import AckableMessage, BrokerMessage
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from application.audit import insert_outbox_in_tx
from application.escalations import (
    ack_escalation,
    check_consultation_sla_timeout,
    close_escalation,
    create_escalation,
)
from application.onboarding import (
    consume_invite,
    create_patient_and_invite,
    record_consents,
    toggle_pause,
    withdraw_consent_stop,
)
from application.outbox import deliver_outbox_item
from application.plans import (
    CreatePlanVersionCommand,
    create_plan_version,
    import_system_protocols,
)
from application.ports import NullTaskDispatcher, OutboundMessage
from application.reminders import (
    close_expired_window,
    dispatch_due_reminder,
    materialize_all,
    record_patient_action,
)
from application.triage import run_triage_and_route
from application.uow import UnitOfWorkFactory
from bot.middlewares import InboundDedupMiddleware
from domain.errors import ForbiddenError, InvalidStateTransitionError
from domain.escalation import EscalationReason, EscalationStatus
from domain.ids import (
    CheckinDefId,
    ConsultationId,
    DoctorId,
    LlmArtifactId,
    OccurrenceId,
    OutboxId,
    PatientId,
)
from domain.protocol.schema import TriageLevel
from infrastructure.clock import MutableClock
from infrastructure.db.models import (
    AdherenceEvent,
    CheckinDef,
    Consultation,
    Doctor,
    DoctorAudit,
    Escalation,
    Invite,
    Outbox,
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ReminderOccurrence,
    TriageSession,
)
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.protocol_files import load_protocol_file
from infrastructure.telegram import FakeChannelAdapter
from worker.broker import create_redis_broker
from worker.scheduler import create_redis_schedule_source
from worker.tasks import run_cleanup_and_retention, sweep_pending_work_once

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROTOCOLS_DIR = PROJECT_ROOT / "protocols"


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


@dataclass(slots=True)
class RecordingDispatcher:
    deliver_outbox_ids: list[OutboxId]
    send_reminder_ids: list[OccurrenceId]
    close_window_ids: list[OccurrenceId]
    check_sla_ids: list[ConsultationId]
    materialize_calls: int = 0
    llm_artifact_ids: list[LlmArtifactId] = field(default_factory=list)

    async def enqueue_deliver_outbox(self, outbox_id: OutboxId) -> None:
        self.deliver_outbox_ids.append(outbox_id)

    async def enqueue_materialize_reminders(self) -> None:
        self.materialize_calls += 1

    async def enqueue_send_reminder(self, occurrence_id: OccurrenceId) -> None:
        self.send_reminder_ids.append(occurrence_id)

    async def enqueue_close_window(self, occurrence_id: OccurrenceId) -> None:
        self.close_window_ids.append(occurrence_id)

    async def enqueue_check_consultation_sla(self, consultation_id: ConsultationId) -> None:
        self.check_sla_ids.append(consultation_id)

    async def enqueue_llm_artifact(self, artifact_id: LlmArtifactId) -> None:
        self.llm_artifact_ids.append(artifact_id)

    async def schedule_send_reminder(self, occurrence_id: OccurrenceId, run_at: datetime) -> None:
        self.send_reminder_ids.append(occurrence_id)

    async def schedule_close_window(self, occurrence_id: OccurrenceId, run_at: datetime) -> None:
        self.close_window_ids.append(occurrence_id)

    async def schedule_consultation_sla(
        self,
        consultation_id: ConsultationId,
        run_at: datetime,
    ) -> None:
        self.check_sla_ids.append(consultation_id)


async def _create_doctor(
    uow_factory: UnitOfWorkFactory,
    clock: MutableClock,
    *,
    telegram_chat_id: int | None = None,
) -> DoctorId:
    doctor_id = DoctorId(uuid4())
    async with uow_factory() as uow:
        uow.session.add(
            Doctor(
                id=doctor_id,
                name="Synthetic Doctor",
                email=f"doc-{doctor_id.hex[:8]}@example.test",
                password_hash="argon2id$synthetic",
                telegram_chat_id=telegram_chat_id,
                is_active=True,
                created_at=clock.now(),
            )
        )
        await uow.commit()
    return doctor_id


async def _create_active_patient_with_plan(
    uow_factory: UnitOfWorkFactory,
    clock: MutableClock,
    *,
    doctor_id: DoctorId,
    tg_user_id: int,
    protocol_file: str = "post_op_recovery.yaml",
    timezone: str = "Europe/Moscow",
) -> tuple[PatientId, UUID]:
    invited = await create_patient_and_invite(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        display_name="Synthetic Patient",
        timezone=timezone,
    )
    await consume_invite(
        uow_factory,
        clock,
        raw_token=invited.raw_token,
        telegram_user_id=tg_user_id,
    )
    await record_consents(
        uow_factory,
        clock,
        patient_id=invited.patient_id,
        reminders_accepted=True,
        doctor_sharing_accepted=True,
    )
    spec = load_protocol_file(PROTOCOLS_DIR / protocol_file)
    plan_res = await create_plan_version(
        uow_factory,
        clock,
        CreatePlanVersionCommand(
            doctor_id=doctor_id,
            patient_id=invited.patient_id,
            spec=spec,
            change_note="Initial version",
        ),
    )
    return (invited.patient_id, plan_res.plan_version_id)


async def _patient_occurrence_ids(
    uow_factory: UnitOfWorkFactory,
    patient_id: PatientId,
) -> list[OccurrenceId]:
    async with uow_factory() as uow:
        rows = (
            await uow.session.scalars(
                select(ReminderOccurrence.id)
                .where(ReminderOccurrence.patient_id == patient_id)
                .order_by(ReminderOccurrence.due_at.asc())
            )
        ).all()
        return [OccurrenceId(rid) for rid in rows]


async def test_double_callback_and_terminal_immutability(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900001)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100001
    )
    await materialize_all(uow_factory, clock, horizon_days=2)
    occ_id = (await _patient_occurrence_ids(uow_factory, patient_id))[0]

    first = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_id, action="taken"
    )
    second = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_id, action="taken"
    )
    after_skip = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_id, action="skipped"
    )
    after_snooze = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_id, action="snoozed"
    )

    assert first.changed is True
    assert first.status == "taken"
    assert second.changed is False
    assert second.status == "taken"
    assert after_skip.changed is False
    assert after_skip.status == "taken"
    assert after_snooze.changed is False
    assert after_snooze.status == "taken"

    async with uow_factory() as uow:
        cnt = await uow.session.scalar(
            select(func.count(AdherenceEvent.id)).where(AdherenceEvent.occurrence_id == occ_id)
        )
        assert cnt == 1


async def test_duplicate_update_id_deduplicated(uow_factory: UnitOfWorkFactory) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC))
    mw = InboundDedupMiddleware(uow_factory, clock)
    calls = 0

    async def handler(_event: object, _data: dict[str, object]) -> str:
        nonlocal calls
        calls += 1
        return "ok"

    update = Update(update_id=555000111)
    first = await mw(handler, update, {})
    second = await mw(handler, update, {})

    assert first == "ok"
    assert second is None
    assert calls == 1


async def test_crash_after_outbox_before_send_recovered(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900003)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100003
    )
    await materialize_all(uow_factory, clock, horizon_days=1)
    occ_id = (await _patient_occurrence_ids(uow_factory, patient_id))[0]

    async with uow_factory() as uow:
        occ = await uow.session.get(ReminderOccurrence, occ_id)
        assert occ is not None
        clock.set(occ.next_send_at)

    # Имитируем падение процесса до постановки задачи в Redis через NullTaskDispatcher
    disp_res = await dispatch_due_reminder(
        uow_factory, clock, occ_id, dispatcher=NullTaskDispatcher()
    )
    assert disp_res.outcome == "dispatched"
    assert len(disp_res.outbox_ids) == 1
    target_oid = disp_res.outbox_ids[0]

    rec = RecordingDispatcher([], [], [], [])
    summary = await sweep_pending_work_once(uow_factory, clock, rec)
    assert summary.pending_outbox >= 1
    assert target_oid in rec.deliver_outbox_ids

    channel = FakeChannelAdapter()
    deliv = await deliver_outbox_item(uow_factory, clock, channel, target_oid)
    assert deliv.outcome == "sent"
    assert len(channel.sent) == 1
    assert channel.sent[0].chat_id == 100003


async def test_crash_after_send_before_sent_commit_safe(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900004)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100004
    )
    await materialize_all(uow_factory, clock, horizon_days=1)
    occ_id = (await _patient_occurrence_ids(uow_factory, patient_id))[0]

    async with uow_factory() as uow:
        occ = await uow.session.get(ReminderOccurrence, occ_id)
        assert occ is not None
        clock.set(occ.next_send_at)

    disp_res = await dispatch_due_reminder(uow_factory, clock, occ_id)
    outbox_id = disp_res.outbox_ids[0]
    channel = FakeChannelAdapter()

    first = await deliver_outbox_item(uow_factory, clock, channel, outbox_id)
    assert first.outcome == "sent"

    # Имитируем падение после отправки в Telegram, но до коммита статуса sent
    async with uow_factory() as uow:
        box = await uow.session.get(Outbox, outbox_id)
        assert box is not None
        box.status = "pending"
        box.sent_at = None
        await uow.commit()

    # Пока действует claim lease (60 сек), повторная отправка не дублируется
    during_lease = await deliver_outbox_item(uow_factory, clock, channel, outbox_id)
    assert during_lease.outcome == "not_due_yet"
    assert len(channel.sent) == 1

    # После истечения lease повторная доставка восстанавливается
    clock.advance(timedelta(seconds=61))
    second = await deliver_outbox_item(uow_factory, clock, channel, outbox_id)
    assert second.outcome == "sent"
    assert len(channel.sent) == 2

    tap1 = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_id, action="taken"
    )
    tap2 = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_id, action="taken"
    )
    assert tap1.changed is True
    assert tap2.changed is False

    async with uow_factory() as uow:
        ev_count = await uow.session.scalar(
            select(func.count(AdherenceEvent.id)).where(AdherenceEvent.occurrence_id == occ_id)
        )
        assert ev_count == 1


async def test_concurrent_workers_single_outbox(uow_factory: UnitOfWorkFactory) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900005)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100005
    )
    await materialize_all(uow_factory, clock, horizon_days=1)
    occ_id = (await _patient_occurrence_ids(uow_factory, patient_id))[0]

    async with uow_factory() as uow:
        occ = await uow.session.get(ReminderOccurrence, occ_id)
        assert occ is not None
        clock.set(occ.next_send_at)

    res1, res2 = await asyncio.gather(
        dispatch_due_reminder(uow_factory, clock, occ_id),
        dispatch_due_reminder(uow_factory, clock, occ_id),
    )
    outcomes = {res1.outcome, res2.outcome}
    assert "dispatched" in outcomes

    async with uow_factory() as uow:
        rem_boxes = (
            await uow.session.scalars(
                select(Outbox).where(
                    Outbox.recipient_id == patient_id,
                    Outbox.dedup_key.like(f"rem:{occ_id.hex}:%"),
                )
            )
        ).all()
        assert len(rem_boxes) == 1


async def test_redis_flushall_recovered_by_sweeper(
    uow_factory: UnitOfWorkFactory,
    redis_url: str,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900006)
    patient_id, ver_id = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100006
    )

    redis_broker = create_redis_broker(redis_url, queue_name=f"adh:r6:{uuid4().hex}")
    sched_source = create_redis_schedule_source(redis_url, prefix=f"adh:sched:{uuid4().hex}")
    await redis_broker.startup()
    await sched_source.startup()

    async with uow_factory() as uow:
        item = await uow.session.scalar(select(PlanItem).where(PlanItem.plan_version_id == ver_id))
        assert item is not None
        now = clock.now()

        occ_sched = OccurrenceId(uuid4())
        occ_snoozed = OccurrenceId(uuid4())
        occ_sent_repeat = OccurrenceId(uuid4())
        occ_expired = OccurrenceId(uuid4())
        uow.session.add_all(
            [
                ReminderOccurrence(
                    id=occ_sched,
                    plan_item_id=item.id,
                    patient_id=patient_id,
                    due_at=now - timedelta(minutes=10),
                    next_send_at=now - timedelta(minutes=5),
                    window_end=now + timedelta(minutes=60),
                    status="scheduled",
                    attempt=0,
                    snooze_count=0,
                ),
                ReminderOccurrence(
                    id=occ_snoozed,
                    plan_item_id=item.id,
                    patient_id=patient_id,
                    due_at=now - timedelta(minutes=20),
                    next_send_at=now - timedelta(minutes=1),
                    window_end=now + timedelta(minutes=50),
                    status="snoozed",
                    attempt=1,
                    snooze_count=1,
                ),
                ReminderOccurrence(
                    id=occ_sent_repeat,
                    plan_item_id=item.id,
                    patient_id=patient_id,
                    due_at=now - timedelta(minutes=30),
                    next_send_at=now - timedelta(minutes=2),
                    window_end=now + timedelta(minutes=40),
                    status="sent",
                    attempt=1,
                    snooze_count=0,
                ),
                ReminderOccurrence(
                    id=occ_expired,
                    plan_item_id=item.id,
                    patient_id=patient_id,
                    due_at=now - timedelta(hours=3),
                    next_send_at=now - timedelta(hours=2),
                    window_end=now - timedelta(minutes=1),
                    status="sent",
                    attempt=1,
                    snooze_count=0,
                ),
            ]
        )
        pending_oid = await insert_outbox_in_tx(
            uow.session,
            recipient_type="patient",
            recipient_id=patient_id,
            message=OutboundMessage(text="Pending before FLUSHALL"),
            dedup_key=f"r6_box:{uuid4().hex}",
            now=now,
        )
        assert pending_oid is not None

        overdue_cons_id = ConsultationId(uuid4())
        uow.session.add(
            Consultation(
                id=overdue_cons_id,
                patient_id=patient_id,
                doctor_id=doc_id,
                status="queued",
                source="button",
                sla_deadline_at=now - timedelta(minutes=5),
                created_at=now - timedelta(hours=5),
            )
        )
        await uow.commit()

    redis_client = Redis.from_url(redis_url)
    try:
        await redis_client.flushall()
    finally:
        await redis_client.aclose()
        await sched_source.shutdown()
        await redis_broker.shutdown()

    rec = RecordingDispatcher([], [], [], [])
    summary = await sweep_pending_work_once(uow_factory, clock, rec)
    assert summary.due_reminders >= 3
    assert summary.expired_windows >= 1
    assert summary.pending_outbox >= 1
    assert summary.overdue_sla >= 1
    assert {occ_sched, occ_snoozed, occ_sent_repeat}.issubset(set(rec.send_reminder_ids))
    assert occ_expired in rec.close_window_ids
    assert pending_oid in rec.deliver_outbox_ids
    assert overdue_cons_id in rec.check_sla_ids

    channel = FakeChannelAdapter()
    for occ_id in (occ_sched, occ_snoozed, occ_sent_repeat):
        res = await dispatch_due_reminder(uow_factory, clock, occ_id)
        assert res.outcome == "dispatched"
    closed_res = await close_expired_window(uow_factory, clock, occ_expired)
    assert closed_res.closed is True
    deliv_res = await deliver_outbox_item(uow_factory, clock, channel, pending_oid)
    assert deliv_res.outcome == "sent"
    sla_res = await check_consultation_sla_timeout(
        uow_factory, clock, consultation_id=overdue_cons_id
    )
    assert sla_res.escalated is True


async def test_redis_stream_unacked_crash_reclaimed(redis_url: str) -> None:
    stream = f"adh:r7:{uuid4().hex}"
    group = f"adh-grp-{uuid4().hex[:8]}"
    b1 = create_redis_broker(
        redis_url,
        queue_name=stream,
        consumer_group_name=group,
        consumer_name="w1",
        xread_block_ms=100,
        idle_timeout_ms=100,
    )
    b2 = create_redis_broker(
        redis_url,
        queue_name=stream,
        consumer_group_name=group,
        consumer_name="w2",
        xread_block_ms=100,
        idle_timeout_ms=100,
    )
    await b1.startup()
    await b2.startup()

    try:
        payload = b'{"task":"deliver_outbox"}'
        await b1.kick(
            BrokerMessage(
                task_id=uuid4().hex,
                task_name="worker.tasks:deliver_outbox",
                message=payload,
                labels={},
            )
        )

        gen1 = b1.listen()
        msg1 = await asyncio.wait_for(anext(gen1), timeout=5.0)
        assert isinstance(msg1, AckableMessage)
        assert msg1.data == payload
        # Воркер w1 «падает» без вызова msg1.ack()
        await gen1.aclose()
        await b1.shutdown()

        await asyncio.sleep(0.18)

        gen2 = b2.listen()
        msg2 = await asyncio.wait_for(anext(gen2), timeout=5.0)
        assert isinstance(msg2, AckableMessage)
        assert msg2.data == payload
        ack_res = msg2.ack()
        if inspect.isawaitable(ack_res):
            await ack_res
        await gen2.aclose()
    finally:
        await b2.shutdown()

    redis_client = Redis.from_url(redis_url)
    try:
        pending_info = await redis_client.xpending(stream, group)
        assert pending_info["pending"] == 0
    finally:
        await redis_client.aclose()


async def test_duplicate_materialize_no_duplicates(uow_factory: UnitOfWorkFactory) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900008)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100008
    )

    first = await materialize_all(uow_factory, clock, horizon_days=3)
    after_first = await _patient_occurrence_ids(uow_factory, patient_id)
    second = await materialize_all(uow_factory, clock, horizon_days=3)
    after_second = await _patient_occurrence_ids(uow_factory, patient_id)
    assert first.created_occurrences > 0
    assert len(after_first) > 0
    assert second.created_occurrences == 0
    assert after_second == after_first


async def test_rate_limit_and_5xx_backoff_then_dead_escalation(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900009)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100009
    )

    async with uow_factory() as uow:
        outbox_id = await insert_outbox_in_tx(
            uow.session,
            recipient_type="patient",
            recipient_id=patient_id,
            message=OutboundMessage(text="Retry test message"),
            dedup_key=f"r9:{uuid4().hex}",
            now=clock.now(),
            max_attempts=3,
        )
        assert outbox_id is not None
        await uow.commit()

    channel = FakeChannelAdapter()
    channel.inject_rate_limit(retry_after_sec=15.0)
    channel.inject_server_error(status_code=502)
    channel.inject_server_error(status_code=502)

    t0 = clock.now()
    r1 = await deliver_outbox_item(uow_factory, clock, channel, outbox_id, jitter_fn=lambda: 1.0)
    assert r1.outcome == "retry_scheduled"
    assert r1.status == "failed"
    assert r1.next_attempt_at is not None
    assert r1.next_attempt_at >= t0 + timedelta(seconds=15)

    clock.set(r1.next_attempt_at)
    r2 = await deliver_outbox_item(uow_factory, clock, channel, outbox_id, jitter_fn=lambda: 1.0)
    assert r2.outcome == "retry_scheduled"
    assert r2.attempts == 2
    assert r2.next_attempt_at is not None

    clock.set(r2.next_attempt_at)
    r3 = await deliver_outbox_item(uow_factory, clock, channel, outbox_id, jitter_fn=lambda: 1.0)
    assert r3.outcome == "dead"
    assert r3.status == "dead"
    assert r3.escalation_id is not None
    assert len(r3.follow_up_outbox_ids) == 1

    async with uow_factory() as uow:
        esc = await uow.session.get(Escalation, r3.escalation_id)
        assert esc is not None
        assert esc.reason == EscalationReason.DELIVERY_DEAD.value


async def test_telegram_403_marks_unreachable_cancels_outbox_and_escalates(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900010)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100010
    )

    async with uow_factory() as uow:
        oid1 = await insert_outbox_in_tx(
            uow.session,
            recipient_type="patient",
            recipient_id=patient_id,
            message=OutboundMessage(text="First msg"),
            dedup_key=f"r10_1:{uuid4().hex}",
            now=clock.now(),
        )
        oid2 = await insert_outbox_in_tx(
            uow.session,
            recipient_type="patient",
            recipient_id=patient_id,
            message=OutboundMessage(text="Queued msg"),
            dedup_key=f"r10_2:{uuid4().hex}",
            now=clock.now(),
        )
        assert oid1 is not None and oid2 is not None
        await uow.commit()

    channel = FakeChannelAdapter()
    channel.inject_bot_blocked()
    res = await deliver_outbox_item(uow_factory, clock, channel, oid1)

    assert res.outcome == "bot_blocked"
    assert res.status == "dead"
    assert res.escalation_id is not None
    assert len(res.follow_up_outbox_ids) == 1

    async with uow_factory() as uow:
        patient = await uow.session.get(Patient, patient_id)
        other_box = await uow.session.get(Outbox, oid2)
        esc = await uow.session.get(Escalation, res.escalation_id)
        assert patient is not None and patient.status == "unreachable"
        assert other_box is not None and other_box.status == "cancelled"
        assert esc is not None and esc.reason == EscalationReason.UNREACHABLE.value


async def test_dst_materialization_persisted_in_postgres(
    uow_factory: UnitOfWorkFactory,
) -> None:
    # Весенний перевод часов в America/New_York (8 марта 2026) и осенний (1 ноября 2026)
    spring_clock = MutableClock(datetime(2026, 3, 7, 12, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, spring_clock, telegram_chat_id=900011)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory,
        spring_clock,
        doctor_id=doc_id,
        tg_user_id=100011,
        timezone="America/New_York",
    )

    spring_mat = await materialize_all(uow_factory, spring_clock, horizon_days=3)
    assert spring_mat.created_occurrences > 0

    ny_tz = ZoneInfo("America/New_York")
    async with uow_factory() as uow:
        spring_occs = (
            await uow.session.scalars(
                select(ReminderOccurrence).where(ReminderOccurrence.patient_id == patient_id)
            )
        ).all()
        assert len(spring_occs) > 0
        assert len({(o.plan_item_id, o.due_at) for o in spring_occs}) == len(spring_occs)
        assert all(o.due_at.tzinfo is not None for o in spring_occs)
        assert any(
            o.due_at.astimezone(ny_tz).utcoffset() == timedelta(hours=-4) for o in spring_occs
        )

    fall_clock = MutableClock(datetime(2026, 10, 31, 12, 0, tzinfo=UTC))
    fall_patient_id, _ = await _create_active_patient_with_plan(
        uow_factory,
        fall_clock,
        doctor_id=doc_id,
        tg_user_id=1000112,
        timezone="America/New_York",
    )
    fall_mat = await materialize_all(uow_factory, fall_clock, horizon_days=3)
    assert fall_mat.created_occurrences > 0
    async with uow_factory() as uow:
        fall_occs = (
            await uow.session.scalars(
                select(ReminderOccurrence).where(ReminderOccurrence.patient_id == fall_patient_id)
            )
        ).all()
        assert len(fall_occs) > 0
        assert len({(o.plan_item_id, o.due_at) for o in fall_occs}) == len(fall_occs)
        assert any(o.due_at.astimezone(ny_tz).utcoffset() == timedelta(hours=-5) for o in fall_occs)


async def test_plan_version_change_cancels_future_old_occurrences(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    imp = await import_system_protocols(uow_factory, clock, protocols_dir=PROTOCOLS_DIR)
    assert imp.loaded == 3

    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900012)
    patient_id, v1_id = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100012
    )
    await materialize_all(uow_factory, clock, horizon_days=3)
    patient_occs = await _patient_occurrence_ids(uow_factory, patient_id)
    assert len(patient_occs) >= 3

    taken_occ = patient_occs[0]
    snoozed_occ = patient_occs[1]
    future_occ = patient_occs[2]

    await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=taken_occ, action="taken"
    )
    async with uow_factory() as uow:
        s_row = await uow.session.get(ReminderOccurrence, snoozed_occ)
        assert s_row is not None
        s_row.status = "snoozed"
        await uow.commit()

    v2_spec = load_protocol_file(PROTOCOLS_DIR / "hypertension_chronic.yaml")
    v2_res = await create_plan_version(
        uow_factory,
        clock,
        CreatePlanVersionCommand(
            doctor_id=doc_id,
            patient_id=patient_id,
            spec=v2_spec,
            change_note="Switch protocol to v2",
        ),
    )

    assert v2_res.version_number == 2
    assert v2_res.cancelled_occurrences >= 2
    assert len(v2_res.outbox_ids) == 1

    async with uow_factory() as uow:
        t_row = await uow.session.get(ReminderOccurrence, taken_occ)
        s_row = await uow.session.get(ReminderOccurrence, snoozed_occ)
        f_row = await uow.session.get(ReminderOccurrence, future_occ)
        v1_row = await uow.session.get(PlanVersion, v1_id)
        audit_row = await uow.session.scalar(
            select(DoctorAudit).where(
                DoctorAudit.entity_id == v2_res.plan_version_id,
                DoctorAudit.action == "create_plan_version",
            )
        )
        assert t_row is not None and t_row.status == "taken"
        assert s_row is not None and s_row.status == "cancelled"
        assert f_row is not None and f_row.status == "cancelled"
        assert v1_row is not None and v1_row.number == 1
        assert audit_row is not None


async def test_foreign_patient_callback_rejected(uow_factory: UnitOfWorkFactory) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900013)
    patient_a, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=1000131
    )
    patient_b, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=1000132
    )
    mat = await materialize_all(uow_factory, clock, horizon_days=1)

    async with uow_factory() as uow:
        occ_a = await uow.session.scalar(
            select(ReminderOccurrence.id).where(ReminderOccurrence.patient_id == patient_a)
        )
        assert occ_a is not None

    with pytest.raises(ForbiddenError):
        await record_patient_action(
            uow_factory,
            clock,
            patient_id=patient_b,
            occurrence_id=OccurrenceId(occ_a),
            action="taken",
        )

    async with uow_factory() as uow:
        row = await uow.session.get(ReminderOccurrence, occ_a)
        assert row is not None and row.status == "scheduled"
        assert mat.created_occurrences > 0


async def test_checkin_corrupted_bool_and_choice_fail_safe_and_red_flag_wins(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 10, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900014)
    patient_id, ver_id = await _create_active_patient_with_plan(
        uow_factory,
        clock,
        doctor_id=doc_id,
        tg_user_id=1000141,
        protocol_file="post_op_recovery.yaml",
    )

    async with uow_factory() as uow:
        cdef = await uow.session.scalar(
            select(CheckinDef).where(CheckinDef.plan_version_id == ver_id)
        )
        assert cdef is not None
        cdef_id = CheckinDefId(cdef.id)

    bad_choice = await run_triage_and_route(
        uow_factory,
        clock,
        patient_id=patient_id,
        trigger="checkin",
        checkin_def_id=cdef_id,
        answers={
            "pain_0_10": 2,
            "body_temp": 36.6,
            "wound_state": "corrupted_opt",
            "feeling": "good",
        },
    )
    assert bad_choice.level is TriageLevel.CONTACT_DOCTOR
    assert bad_choice.reason == "insufficient_data"
    assert bad_choice.consultation_id is not None

    # Красный флаг (pain_0_10=9) всегда перебивает некорректное поле
    rf_with_bad_choice = await run_triage_and_route(
        uow_factory,
        clock,
        patient_id=patient_id,
        trigger="checkin",
        checkin_def_id=cdef_id,
        answers={
            "pain_0_10": 9,
            "body_temp": 36.6,
            "wound_state": "corrupted_opt",
            "feeling": "good",
        },
    )
    assert rf_with_bad_choice.level is TriageLevel.URGENT
    assert rf_with_bad_choice.escalation_id is not None

    # Некорректный bool на протоколе antibiotic_course.yaml -> fail-safe contact_doctor
    abx_patient_id, abx_ver_id = await _create_active_patient_with_plan(
        uow_factory,
        clock,
        doctor_id=doc_id,
        tg_user_id=1000142,
        protocol_file="antibiotic_course.yaml",
    )
    async with uow_factory() as uow:
        abx_cdef = await uow.session.scalar(
            select(CheckinDef).where(CheckinDef.plan_version_id == abx_ver_id)
        )
        assert abx_cdef is not None
        abx_cdef_id = CheckinDefId(abx_cdef.id)

    bad_bool = await run_triage_and_route(
        uow_factory,
        clock,
        patient_id=abx_patient_id,
        trigger="checkin",
        checkin_def_id=abx_cdef_id,
        answers={"allergy_edema_or_breathing": "yes_not_bool"},
    )
    assert bad_bool.level is TriageLevel.CONTACT_DOCTOR
    assert bad_bool.reason == "insufficient_data"

    async with uow_factory() as uow:
        ts = await uow.session.get(TriageSession, bad_choice.triage_session_id)
        assert ts is not None


async def test_escalation_ack_close_and_forbidden_transition(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 11, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900015)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100015
    )

    created = await create_escalation(
        uow_factory,
        clock,
        patient_id=patient_id,
        reason=EscalationReason.RED_FLAG,
        level=TriageLevel.URGENT,
        context={"source": "test"},
    )
    esc_id = created.escalation_id

    ack1 = await ack_escalation(uow_factory, clock, escalation_id=esc_id, doctor_id=doc_id)
    ack2 = await ack_escalation(uow_factory, clock, escalation_id=esc_id, doctor_id=doc_id)
    closed = await close_escalation(uow_factory, clock, escalation_id=esc_id, doctor_id=doc_id)

    assert ack1.changed is True and ack1.status is EscalationStatus.ACK
    assert ack2.changed is False and ack2.status is EscalationStatus.ACK
    assert closed.changed is True and closed.status is EscalationStatus.CLOSED

    with pytest.raises(InvalidStateTransitionError):
        await ack_escalation(uow_factory, clock, escalation_id=esc_id, doctor_id=doc_id)


async def test_adherence_soft_nudge_at_k_minus_1_and_miss_streak_escalation_at_k(
    uow_factory: UnitOfWorkFactory,
) -> None:
    # Протокол post_op_recovery задаёт consecutive_misses = 3 (K = 3, soft nudge на K - 1 = 2)
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900016)
    patient_id, ver_id = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100016
    )
    await materialize_all(uow_factory, clock, horizon_days=3)

    async with uow_factory() as uow:
        item = await uow.session.scalar(select(PlanItem).where(PlanItem.plan_version_id == ver_id))
        assert item is not None
        occ_rows = (
            await uow.session.scalars(
                select(ReminderOccurrence)
                .where(
                    ReminderOccurrence.patient_id == patient_id,
                    ReminderOccurrence.plan_item_id == item.id,
                )
                .order_by(ReminderOccurrence.due_at.asc())
            )
        ).all()
        assert len(occ_rows) >= 3
        occ_ids = [OccurrenceId(r.id) for r in occ_rows[:3]]
        occ_windows = [r.window_end for r in occ_rows[:3]]

    # 1-й пропуск: ни мягкого напоминания, ни эскалации miss_streak
    clock.set(occ_windows[0])
    r1 = await close_expired_window(uow_factory, clock, occ_ids[0])
    assert r1.closed is True
    assert r1.status == "missed"
    assert len(r1.escalation_ids) == 0
    assert len(r1.outbox_ids) == 0

    # 2-й подряд пропуск (K - 1): должен сразу сформироваться soft nudge в outbox
    clock.set(occ_windows[1])
    r2 = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_ids[1], action="skipped"
    )
    assert r2.changed is True
    assert len(r2.escalation_ids) == 0
    assert len(r2.outbox_ids) == 1
    async with uow_factory() as uow:
        nudge_box = await uow.session.get(Outbox, r2.outbox_ids[0])
        assert nudge_box is not None
        assert nudge_box.dedup_key.startswith("nudge:")

    # 3-й подряд пропуск (K): должна сразу создаться эскалация miss_streak
    clock.set(occ_windows[2])
    r3 = await close_expired_window(uow_factory, clock, occ_ids[2])
    assert r3.closed is True
    assert len(r3.escalation_ids) >= 1
    async with uow_factory() as uow:
        escs = (
            await uow.session.scalars(
                select(Escalation).where(Escalation.id.in_(list(r3.escalation_ids)))
            )
        ).all()
        assert any(e.reason == EscalationReason.MISS_STREAK.value for e in escs)


async def test_second_snooze_dispatches_on_hypertension_chronic(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900017)
    patient_id, ver_id = await _create_active_patient_with_plan(
        uow_factory,
        clock,
        doctor_id=doc_id,
        tg_user_id=100017,
        protocol_file="hypertension_chronic.yaml",
    )
    await materialize_all(uow_factory, clock, horizon_days=1)

    async with uow_factory() as uow:
        bp_item = await uow.session.scalar(
            select(PlanItem).where(
                PlanItem.plan_version_id == ver_id,
                PlanItem.kind == "measurement",
            )
        )
        assert bp_item is not None
        occ = await uow.session.scalar(
            select(ReminderOccurrence)
            .where(
                ReminderOccurrence.patient_id == patient_id,
                ReminderOccurrence.plan_item_id == bp_item.id,
            )
            .order_by(ReminderOccurrence.due_at.asc())
        )
        assert occ is not None
        occ_id = OccurrenceId(occ.id)
        first_due = occ.next_send_at

    # Первичная отправка (attempt=1)
    clock.set(first_due)
    d1 = await dispatch_due_reminder(uow_factory, clock, occ_id)
    assert d1.outcome == "dispatched" and d1.attempt == 1

    # Первый snooze и доставка напоминания (attempt=2)
    clock.advance(timedelta(minutes=5))
    z1 = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_id, action="snoozed"
    )
    assert z1.changed is True and z1.next_send_at is not None
    clock.set(z1.next_send_at)
    d2 = await dispatch_due_reminder(uow_factory, clock, occ_id)
    assert d2.outcome == "dispatched" and d2.attempt == 2

    # Второй snooze (repeat_count=1, max_snoozes=2): должен отправиться (attempt=3)
    clock.advance(timedelta(minutes=5))
    z2 = await record_patient_action(
        uow_factory, clock, patient_id=patient_id, occurrence_id=occ_id, action="snoozed"
    )
    assert z2.changed is True and z2.next_send_at is not None
    clock.set(z2.next_send_at)
    d3 = await dispatch_due_reminder(uow_factory, clock, occ_id)
    assert d3.outcome == "dispatched"
    assert d3.attempt == 3
    assert len(d3.outbox_ids) == 1


async def test_pause_stop_and_plan_v2_window_and_sla_safety(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900018)
    patient_id, _ = await _create_active_patient_with_plan(
        uow_factory, clock, doctor_id=doc_id, tg_user_id=100018
    )
    await materialize_all(uow_factory, clock, horizon_days=2)
    occs = await _patient_occurrence_ids(uow_factory, patient_id)
    assert len(occs) >= 2

    # Пауза врачом синхронизирует Plan.status -> paused; возобновление пациентом -> active
    await toggle_pause(
        uow_factory, clock, patient_id=patient_id, paused=True, actor_doctor_id=doc_id
    )
    async with uow_factory() as uow:
        plan_paused = await uow.session.scalar(select(Plan).where(Plan.patient_id == patient_id))
        assert plan_paused is not None and plan_paused.status == "paused"

    # Истёкшее на паузе окно отменяется и не засчитывается как missed
    async with uow_factory() as uow:
        occ0 = await uow.session.get(ReminderOccurrence, occs[0])
        assert occ0 is not None
        clock.set(occ0.window_end + timedelta(minutes=1))
    closed_paused = await close_expired_window(uow_factory, clock, occs[0])
    assert closed_paused.closed is True
    assert closed_paused.status == "cancelled"
    assert len(closed_paused.escalation_ids) == 0

    await toggle_pause(uow_factory, clock, patient_id=patient_id, paused=False)
    async with uow_factory() as uow:
        plan_resumed = await uow.session.scalar(select(Plan).where(Plan.patient_id == patient_id))
        assert plan_resumed is not None and plan_resumed.status == "active"

    # /stop отменяет sent-напоминания и закрывает открытую консультацию (SLA не срабатывает)
    cons_id = ConsultationId(uuid4())
    async with uow_factory() as uow:
        occ1 = await uow.session.get(ReminderOccurrence, occs[1])
        assert occ1 is not None
        occ1.status = "sent"
        uow.session.add(
            Consultation(
                id=cons_id,
                patient_id=patient_id,
                doctor_id=doc_id,
                status="queued",
                source="button",
                sla_deadline_at=clock.now() - timedelta(minutes=10),
                created_at=clock.now() - timedelta(hours=5),
            )
        )
        await uow.commit()

    stop_res = await withdraw_consent_stop(uow_factory, clock, patient_id=patient_id)
    assert stop_res.cancelled_occurrences >= 1

    async with uow_factory() as uow:
        occ1_after = await uow.session.get(ReminderOccurrence, occs[1])
        cons_after = await uow.session.get(Consultation, cons_id)
        assert occ1_after is not None and occ1_after.status == "cancelled"
        assert cons_after is not None and cons_after.status == "closed"
        assert cons_after.sla_deadline_at is None

    sla_res = await check_consultation_sla_timeout(uow_factory, clock, consultation_id=cons_id)
    assert sla_res.escalated is False


async def test_cleanup_and_retention_erases_stale_invited_patient(
    uow_factory: UnitOfWorkFactory,
) -> None:
    clock = MutableClock(datetime(2026, 1, 1, 10, 0, tzinfo=UTC))
    doc_id = await _create_doctor(uow_factory, clock, telegram_chat_id=900019)

    stale_invited = await create_patient_and_invite(
        uow_factory,
        clock,
        doctor_id=doc_id,
        display_name="Stale Invited Patient",
        invite_ttl_hours=24,
    )
    active_invite_patient = await create_patient_and_invite(
        uow_factory,
        clock,
        doctor_id=doc_id,
        display_name="Fresh Invite Patient",
        invite_ttl_hours=24,
    )

    clock.advance(timedelta(days=40))
    async with uow_factory() as uow:
        uow.session.add(
            Invite(
                id=uuid4(),
                patient_id=active_invite_patient.patient_id,
                token_hash=uuid4().hex + uuid4().hex,
                expires_at=clock.now() + timedelta(hours=48),
                used_at=None,
                created_at=clock.now(),
            )
        )
        await uow.commit()

    summary = await run_cleanup_and_retention(uow_factory, clock, retention_days=30)
    assert summary.erased_patients >= 1

    async with uow_factory() as uow:
        p_stale = await uow.session.get(Patient, stale_invited.patient_id)
        p_kept = await uow.session.get(Patient, active_invite_patient.patient_id)
        assert p_stale is not None and p_stale.deleted_at is not None
        assert p_kept is not None and p_kept.deleted_at is None
