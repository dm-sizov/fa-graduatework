from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import structlog
from aiogram.types import Message
from sqlalchemy.exc import IntegrityError
from taskiq import TaskiqState

import application.onboarding.service as onboarding_service
import application.outbox.service as outbox_service
import application.reminders.service as reminders_service
import application.triage.service as triage_service
import worker.broker as worker_broker
import worker.scheduler as worker_scheduler
from application.ports import NullTaskDispatcher
from application.triage import handle_free_text, run_triage_and_route
from application.uow import UnitOfWorkFactory
from bot.handlers.red_flag_guard import RedFlagTextFilter
from bot.middlewares import ActorContext
from domain.errors import ConflictError, NotFoundError
from domain.ids import CheckinDefId, ConsultationId, OccurrenceId, OutboxId, PatientId
from domain.protocol.schema import TriageLevel
from i18n import t
from infrastructure.clock import MutableClock
from infrastructure.config import Settings
from infrastructure.db.models import (
    CheckinDef,
    CheckinResponse,
    Doctor,
    Invite,
    MetricDef,
    Outbox,
    Patient,
    Plan,
    PlanItem,
    PlanVersion,
    ReminderOccurrence,
    TriageRule,
)
from infrastructure.storage import AttachmentStorage
from infrastructure.telegram import FakeChannelAdapter


class _FakeScalarsResult:
    def __init__(self, items: Sequence[object]) -> None:
        self._items = list(items)

    def all(self) -> list[object]:
        return list(self._items)


class _FakeAsyncSession:
    """Минимальный стаб асинхронной сессии для модульной проверки сервис-логики."""

    def __init__(
        self,
        *,
        get_map: dict[tuple[type[object], object], object] | None = None,
        scalar_queue: list[object] | None = None,
        scalars_queue: list[Sequence[object]] | None = None,
        commit_error: Exception | None = None,
    ) -> None:
        self._get_map = get_map or {}
        self._scalar_queue = list(scalar_queue or [])
        self._scalars_queue = list(scalars_queue or [])
        self._commit_error = commit_error
        self.added: list[object] = []
        self.committed = False
        self.rolled_back = False
        self.flushed = 0

    def in_transaction(self) -> bool:
        return not self.committed and not self.rolled_back

    async def get(self, model: type[object], ident: object) -> object | None:
        return self._get_map.get((model, ident))

    async def scalar(self, _stmt: object) -> object | None:
        return self._scalar_queue.pop(0) if self._scalar_queue else None

    async def scalars(self, _stmt: object) -> _FakeScalarsResult:
        items = self._scalars_queue.pop(0) if self._scalars_queue else ()
        return _FakeScalarsResult(items)

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        self.flushed += 1

    async def commit(self) -> None:
        if self._commit_error is not None:
            raise self._commit_error
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True

    async def close(self) -> None:
        return None


class _FakeUoW:
    def __init__(self, session: _FakeAsyncSession) -> None:
        self.session = session

    async def __aenter__(self) -> _FakeUoW:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is not None or self.session.in_transaction():
            await self.session.rollback()

    async def flush(self) -> None:
        await self.session.flush()

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()


class _FakeUoWFactory:
    def __init__(self, session: _FakeAsyncSession) -> None:
        self._session = session

    def __call__(self) -> _FakeUoW:
        return _FakeUoW(self._session)


def _make_patient() -> Patient:
    return Patient(
        id=uuid4(),
        doctor_id=uuid4(),
        pseudo_id=uuid4(),
        display_name="Synthetic Unit Patient",
        telegram_user_id=777001,
        timezone="Europe/Moscow",
        status="active",
        quiet_hours=None,
        locale="ru",
        show_medication_names=False,
        created_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
    )


def _make_plan_version(plan_id: UUID) -> PlanVersion:
    return PlanVersion(
        id=uuid4(),
        plan_id=plan_id,
        number=1,
        author_doctor_id=uuid4(),
        change_note="",
        faq_json=[],
        educational_cards_json=[],
        red_flag_keywords=[],
        triage_default_level="ok",
        created_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
    )


@pytest.mark.parametrize("case", ["no_plan", "missing_cdef", "stale_version"])
async def test_triage_rejects_missing_or_stale_checkin_def_before_insert(case: str) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 10, 0, tzinfo=UTC))
    patient = _make_patient()
    plan_id = uuid4()
    plan_ver = _make_plan_version(plan_id)
    plan = Plan(
        id=plan_id,
        patient_id=patient.id,
        template_id=None,
        status="active",
        current_version_id=plan_ver.id,
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    cdef_id = CheckinDefId(uuid4())
    stale_cdef = CheckinDef(
        id=cdef_id,
        plan_version_id=uuid4(),
        slug="old_checkin",
        title="Old",
        schedule={"times": ["19:00"], "days_of_week": [1, 2, 3, 4, 5, 6, 7]},
        questions=[],
    )

    if case == "no_plan":
        session = _FakeAsyncSession(
            get_map={(Patient, patient.id): patient},
            scalar_queue=[None],
        )
    elif case == "missing_cdef":
        session = _FakeAsyncSession(
            get_map={(Patient, patient.id): patient, (PlanVersion, plan_ver.id): plan_ver},
            scalar_queue=[plan],
        )
    else:
        session = _FakeAsyncSession(
            get_map={
                (Patient, patient.id): patient,
                (PlanVersion, plan_ver.id): plan_ver,
                (CheckinDef, cdef_id): stale_cdef,
            },
            scalar_queue=[plan],
        )

    with pytest.raises(NotFoundError):
        await run_triage_and_route(
            _FakeUoWFactory(session),
            clock,
            patient_id=PatientId(patient.id),
            trigger="checkin",
            checkin_def_id=cdef_id,
            answers={"pain_0_10": 3},
        )
    assert not any(isinstance(obj, CheckinResponse) for obj in session.added)


async def test_triage_red_flag_survives_corrupted_sibling_rule_and_promotes_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 10, 0, tzinfo=UTC))
    patient = _make_patient()
    plan_id = uuid4()
    plan_ver = _make_plan_version(plan_id)
    plan = Plan(
        id=plan_id,
        patient_id=patient.id,
        template_id=None,
        status="active",
        current_version_id=plan_ver.id,
        created_at=clock.now(),
        updated_at=clock.now(),
    )

    corrupted_low_rule = TriageRule(
        id=uuid4(),
        plan_version_id=plan_ver.id,
        rule_code="corrupted_watch_rule",
        priority=10,
        condition={"source": "answer", "key": "pain_0_10", "op": "INVALID_OP", "value": 1},
        level="watch",
        message_key="watch_default",
        is_red_flag=False,
    )
    valid_red_flag_rule = TriageRule(
        id=uuid4(),
        plan_version_id=plan_ver.id,
        rule_code="urgent_pain_rf",
        priority=100,
        condition={"source": "answer", "key": "pain_0_10", "op": ">=", "value": 8},
        level="urgent",
        message_key="urgent_bleeding",
        is_red_flag=True,
    )
    bad_metric = MetricDef(
        id=uuid4(),
        plan_version_id=plan_ver.id,
        key="broken_metric",
        title="Broken",
        unit="u",
        min_value=100.0,
        max_value=10.0,
        schedule=None,
    )

    fake_esc = SimpleNamespace(escalation_id=uuid4(), created=True, outbox_id=None)
    monkeypatch.setattr(
        triage_service,
        "create_escalation_in_tx",
        AsyncMock(return_value=fake_esc),
    )

    # При активном красном флаге и повреждённом соседнем правиле всегда побеждает URGENT
    s_urgent = _FakeAsyncSession(
        get_map={(Patient, patient.id): patient, (PlanVersion, plan_ver.id): plan_ver},
        scalar_queue=[plan],
        scalars_queue=[[corrupted_low_rule, valid_red_flag_rule], [bad_metric]],
    )
    with structlog.testing.capture_logs() as logs_urgent:
        res_urgent = await run_triage_and_route(
            _FakeUoWFactory(s_urgent),
            clock,
            patient_id=PatientId(patient.id),
            trigger="button",
            answers={"pain_0_10": 9},
        )
    assert res_urgent.level is TriageLevel.URGENT
    assert "urgent_pain_rf" in res_urgent.matched_rule_codes
    assert any(entry.get("event") == "triage_definition_load_failed" for entry in logs_urgent)

    # Без красного флага сбой разбора поднимает результат до fail-safe CONTACT_DOCTOR
    s_fail_safe = _FakeAsyncSession(
        get_map={(Patient, patient.id): patient, (PlanVersion, plan_ver.id): plan_ver},
        scalar_queue=[plan],
        scalars_queue=[[corrupted_low_rule, valid_red_flag_rule], []],
    )
    with structlog.testing.capture_logs() as logs_fs:
        res_fs = await run_triage_and_route(
            _FakeUoWFactory(s_fail_safe),
            clock,
            patient_id=PatientId(patient.id),
            trigger="button",
            answers={"pain_0_10": 2},
        )
    assert res_fs.level is TriageLevel.CONTACT_DOCTOR
    assert res_fs.reason == "engine_error"
    assert res_fs.is_fail_safe is True
    assert res_fs.message_key == "contact_default"
    assert any(entry.get("event") == "triage_definition_load_failed" for entry in logs_fs)


async def test_dispatch_allows_second_snooze_beyond_repeat_count_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    patient = _make_patient()
    plan_id = uuid4()
    ver = _make_plan_version(plan_id)
    plan = Plan(
        id=plan_id,
        patient_id=patient.id,
        template_id=None,
        status="active",
        current_version_id=ver.id,
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    item = PlanItem(
        id=uuid4(),
        plan_version_id=ver.id,
        kind="measurement",
        title="Измерение АД",
        instructions="Измерьте давление.",
        schedule={"times": ["08:30"], "days_of_week": [1, 2, 3, 4, 5, 6, 7]},
        window_minutes=120,
        remind_policy={
            "repeat_count": 1,
            "repeat_every_min": 30,
            "max_snoozes": 2,
            "snooze_minutes": 20,
        },
        escalation_policy={"consecutive_misses": 4, "rate_threshold": 0.6, "rate_window_days": 7},
    )
    occ_snoozed = ReminderOccurrence(
        id=uuid4(),
        plan_item_id=item.id,
        patient_id=patient.id,
        due_at=clock.now() - timedelta(minutes=45),
        next_send_at=clock.now(),
        window_end=clock.now() + timedelta(minutes=75),
        status="snoozed",
        attempt=2,
        snooze_count=2,
        first_sent_at=clock.now() - timedelta(minutes=45),
    )

    inserted_dedup_keys: list[str] = []

    async def _fake_insert_outbox(
        _session: object,
        *,
        dedup_key: str,
        **_kwargs: object,
    ) -> OutboxId:
        inserted_dedup_keys.append(dedup_key)
        return OutboxId(uuid4())

    monkeypatch.setattr(reminders_service, "insert_outbox_in_tx", _fake_insert_outbox)

    s1 = _FakeAsyncSession(
        get_map={
            (Patient, patient.id): patient,
            (PlanItem, item.id): item,
            (PlanVersion, ver.id): ver,
            (Plan, plan.id): plan,
        },
        scalar_queue=[occ_snoozed],
    )
    res_snooze2 = await reminders_service.dispatch_due_reminder(
        _FakeUoWFactory(s1),
        clock,
        OccurrenceId(occ_snoozed.id),
    )
    assert res_snooze2.outcome == "dispatched"
    assert res_snooze2.attempt == 3
    assert inserted_dedup_keys == [f"rem:{occ_snoozed.id.hex}:att:3"]

    occ_sent_capped = ReminderOccurrence(
        id=uuid4(),
        plan_item_id=item.id,
        patient_id=patient.id,
        due_at=clock.now() - timedelta(minutes=45),
        next_send_at=clock.now(),
        window_end=clock.now() + timedelta(minutes=75),
        status="sent",
        attempt=2,
        snooze_count=0,
        first_sent_at=clock.now() - timedelta(minutes=45),
    )
    s2 = _FakeAsyncSession(
        get_map={
            (Patient, patient.id): patient,
            (PlanItem, item.id): item,
            (PlanVersion, ver.id): ver,
            (Plan, plan.id): plan,
        },
        scalar_queue=[occ_sent_capped],
    )
    res_cap = await reminders_service.dispatch_due_reminder(
        _FakeUoWFactory(s2),
        clock,
        OccurrenceId(occ_sent_capped.id),
    )
    assert res_cap.outcome == "max_attempts_reached"


async def test_outbox_malformed_payload_marked_dead_without_channel_send() -> None:
    clock = MutableClock(datetime(2026, 12, 10, 10, 0, tzinfo=UTC))
    patient = _make_patient()
    oid = OutboxId(uuid4())
    bad_box = Outbox(
        id=oid,
        recipient_type="patient",
        recipient_id=patient.id,
        channel="telegram",
        payload={"unexpected_key": 123},
        status="pending",
        attempts=0,
        max_attempts=5,
        next_attempt_at=clock.now(),
        dedup_key=f"bad:{oid.hex}",
        created_at=clock.now(),
    )
    session = _FakeAsyncSession(
        get_map={(Patient, patient.id): patient},
        scalar_queue=[bad_box],
    )
    channel = FakeChannelAdapter()

    with structlog.testing.capture_logs() as logs:
        res = await outbox_service.deliver_outbox_item(
            _FakeUoWFactory(session),
            clock,
            channel,
            oid,
        )

    assert res.outcome == "dead"
    assert res.status == "dead"
    assert bad_box.status == "dead"
    assert bad_box.last_error_code == "PAYLOAD_INVALID"
    assert bad_box.attempts == 1
    assert len(channel.sent) == 0
    assert any(entry.get("event") == "outbox_payload_invalid" for entry in logs)


async def test_consume_invite_translates_unique_telegram_user_integrity_error() -> None:
    clock = MutableClock(datetime(2026, 12, 10, 10, 0, tzinfo=UTC))
    patient = _make_patient()
    patient.status = "invited"
    patient.telegram_user_id = None
    invite = Invite(
        id=uuid4(),
        patient_id=patient.id,
        token_hash="unused",
        expires_at=clock.now() + timedelta(hours=1),
        used_at=None,
        created_at=clock.now(),
    )
    integrity_exc = IntegrityError(
        "UPDATE patient",
        {},
        Exception('duplicate key value violates unique constraint "uq_patient_telegram_user_id"'),
    )
    session = _FakeAsyncSession(
        scalar_queue=[patient.id, patient, invite, None],
        commit_error=integrity_exc,
    )

    with pytest.raises(ConflictError):
        await onboarding_service.consume_invite(
            _FakeUoWFactory(session),
            clock,
            raw_token="raw-invite-token",
            telegram_user_id=999001,
        )
    assert session.rolled_back is True


async def test_worker_startup_shutdown_and_scheduler_configure_logging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    logged_levels: list[str] = []
    monkeypatch.setattr(worker_broker, "configure_logging", logged_levels.append)
    monkeypatch.setattr(worker_scheduler, "configure_logging", logged_levels.append)

    dev_cfg = Settings(app_env="dev", log_level="WARNING", uploads_dir=tmp_path)
    close_session = AsyncMock()
    dispose_engine = AsyncMock()
    fake_bot = SimpleNamespace(session=SimpleNamespace(close=close_session))
    fake_engine = SimpleNamespace(dispose=dispose_engine)
    fake_rt = worker_broker.WorkerRuntime(
        uow_factory=_FakeUoWFactory(_FakeAsyncSession()),
        clock=MutableClock(datetime(2026, 12, 10, 10, 0, tzinfo=UTC)),
        channel=FakeChannelAdapter(),
        dispatcher=NullTaskDispatcher(),
        storage=AttachmentStorage(tmp_path),
        settings=dev_cfg,
        engine=fake_engine,
        bot=fake_bot,
    )

    monkeypatch.setattr(worker_broker, "get_settings", lambda: dev_cfg)
    monkeypatch.setattr(worker_broker, "_build_default_runtime", lambda _cfg: fake_rt)
    worker_broker.reset_worker_runtime()

    await worker_broker._on_worker_startup(TaskiqState())
    assert logged_levels == ["WARNING"]
    assert worker_broker.get_worker_runtime() is fake_rt

    await worker_broker._on_worker_shutdown(TaskiqState())
    close_session.assert_awaited_once()
    dispose_engine.assert_awaited_once()
    assert worker_broker._runtime is None

    worker_scheduler.create_scheduler(
        worker_broker.broker,
        source=worker_scheduler.InMemoryScheduleSource(),
        settings=dev_cfg,
    )
    assert logged_levels == ["WARNING", "WARNING"]


async def test_handle_free_text_dose_question_queues_doctor_outbox_alert() -> None:
    clock = MutableClock(datetime(2026, 12, 15, 14, 0, tzinfo=UTC))
    patient = _make_patient()
    doctor = Doctor(
        id=patient.doctor_id,
        name="Врач Карпов А.Н.",
        email="doc@example.test",
        password_hash="$argon2id$stub",
        telegram_chat_id=999123,
        llm_enabled=False,
        is_active=True,
        created_at=clock.now(),
    )
    expected_outbox_id = uuid4()
    captured_outbox: list[dict[str, object]] = []

    class _OutboxCapturingSession(_FakeAsyncSession):
        async def scalar(self, stmt: object) -> object | None:
            compile_fn = getattr(stmt, "compile", None)
            if callable(compile_fn):
                params = getattr(compile_fn(), "params", None)
                if isinstance(params, dict) and isinstance(params.get("payload"), dict):
                    captured_outbox.append(dict(params))
            return await super().scalar(stmt)

    class _RecordingDispatcher(NullTaskDispatcher):
        def __init__(self) -> None:
            self.delivered: list[OutboxId] = []
            self.scheduled_sla: list[tuple[ConsultationId, datetime]] = []

        async def enqueue_deliver_outbox(self, outbox_id: OutboxId) -> None:
            self.delivered.append(outbox_id)

        async def schedule_consultation_sla(
            self,
            consultation_id: ConsultationId,
            run_at: datetime,
        ) -> None:
            self.scheduled_sla.append((consultation_id, run_at))

    session = _OutboxCapturingSession(
        get_map={(Patient, patient.id): patient, (Doctor, doctor.id): doctor},
        scalar_queue=[None, expected_outbox_id],
    )
    dispatcher = _RecordingDispatcher()
    question_text = "Можно ли уменьшить дозу препарата вдвое?"

    res = await handle_free_text(
        _FakeUoWFactory(session),
        clock,
        patient_id=PatientId(patient.id),
        text=question_text,
        base_url="https://cabinet.example.test",
        dispatcher=dispatcher,
    )

    assert res.outcome == "dose_refusal"
    assert res.consultation_id is not None
    assert res.outbox_ids == (OutboxId(expected_outbox_id),)
    assert session.committed is True
    assert len(captured_outbox) == 1
    row = captured_outbox[0]
    assert row["recipient_type"] == "doctor"
    assert row["recipient_id"] == doctor.id
    assert row["dedup_key"] == f"cons_open:{res.consultation_id.hex}"
    payload = row["payload"]
    assert isinstance(payload, dict)
    alert_text = str(payload["text"])
    assert t("alert_consultation_dose_question") in alert_text
    assert f"/consultations?consultation_id={res.consultation_id}" in alert_text
    assert str(patient.pseudo_id)[:8] in alert_text
    assert question_text not in alert_text
    assert dispatcher.delivered == [OutboxId(expected_outbox_id)]
    assert dispatcher.scheduled_sla == [
        (res.consultation_id, clock.now() + timedelta(hours=4)),
    ]


async def test_red_flag_guard_checks_command_arguments_and_unknown_slash_commands() -> None:

    rf_filter = RedFlagTextFilter()
    actor = ActorContext(
        telegram_user_id=777001,
        patient_id=None,
        patient_pseudo_id=None,
        patient_status=None,
        doctor_id=None,
    )
    uow_factory = cast(UnitOfWorkFactory, _FakeUoWFactory(_FakeAsyncSession()))

    def _msg(text: str) -> Message:
        return cast(Message, SimpleNamespace(text=text, caption=None))

    # Red flags inside known command args or unknown /-commands MUST be intercepted
    assert await rf_filter(_msg("/ask у меня боль в груди"), actor, uow_factory) is True
    assert await rf_filter(_msg("/ask@demo_bot температура: 39.5"), actor, uow_factory) is True
    assert await rf_filter(_msg("/боль в груди"), actor, uow_factory) is True
    assert await rf_filter(_msg("/задыхаюсь"), actor, uow_factory) is True
    assert await rf_filter(_msg("/unknown разошлись швы"), actor, uow_factory) is True

    # Normal commands without red flags pass through untouched
    assert await rf_filter(_msg("/start"), actor, uow_factory) is False
    assert await rf_filter(_msg("/plan"), actor, uow_factory) is False
    assert await rf_filter(_msg("/ask"), actor, uow_factory) is False
    assert await rf_filter(_msg("/ask когда пить следующую таблетку?"), actor, uow_factory) is False
    assert await rf_filter(_msg("/start invite_token_abc123"), actor, uow_factory) is False
