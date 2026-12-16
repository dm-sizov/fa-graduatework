from __future__ import annotations

import csv
import io
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import TypeVar, cast
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, TelegramMethod
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from taskiq import InMemoryBroker
from testcontainers.postgres import PostgresContainer

from application.consultations import (
    AttachmentInput,
    add_doctor_reply,
    add_patient_message,
    close_consultation,
)
from application.dialog import DoctorBindResult
from application.metrics import (
    CSV_HEADERS,
    export_anonymized_csv,
    get_doctor_overview,
    get_patient_summary,
)
from application.onboarding import DELETED_PATIENT_DISPLAY_NAME, create_patient_and_invite
from application.outbox import deliver_outbox_item
from application.plans import CreatePlanVersionCommand, create_plan_version
from application.reminders import close_expired_window, dispatch_due_reminder, materialize_all
from application.uow import UnitOfWork, UnitOfWorkFactory
from bot.main import create_dispatcher
from domain.errors import InvalidStateTransitionError, NotFoundError, ValidationError
from domain.ids import (
    ConsultationId,
    DoctorId,
    EscalationId,
    LlmArtifactId,
    OccurrenceId,
    OutboxId,
    PatientId,
)
from i18n import t
from infrastructure.clock import MutableClock
from infrastructure.config import Settings
from infrastructure.db.models import (
    AdherenceEvent,
    Consent,
    Consultation,
    ConsultationAttachment,
    ConsultationMessage,
    DialogState,
    Doctor,
    DoctorAudit,
    Escalation,
    EventLog,
    MetricEntry,
    Patient,
    ReminderOccurrence,
    TriageSession,
)
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.protocol_files import load_protocol_file
from infrastructure.storage import AttachmentStorage
from infrastructure.telegram import FakeChannelAdapter

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROTOCOLS_DIR = PROJECT_ROOT / "protocols"
BASE_URL = "https://cabinet.example.test"
DOCTOR_CHAT_ID = 900101
FOREIGN_DOCTOR_CHAT_ID = 900202
PATIENT_TG_ID = 500101
PATIENT_DISPLAY_NAME = "Тимофеев Виктор Олегович"
VALID_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"

_TelegramT = TypeVar("_TelegramT")


def _list_files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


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


class FakeBotSession(BaseSession):
    """Тестовая сессия aiogram для захвата ответов хендлеров без сетевых запросов."""

    def __init__(self) -> None:
        super().__init__()
        self.sent_messages: list[SendMessage] = []
        self.edited_messages: list[EditMessageText] = []
        self.answered_callbacks: list[AnswerCallbackQuery] = []
        self._next_message_id = 1000

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[_TelegramT],
        *_args: object,
        **_kwargs: object,
    ) -> _TelegramT:
        del bot
        if isinstance(method, SendMessage):
            self.sent_messages.append(method)
            self._next_message_id += 1
            chat_id = int(method.chat_id) if isinstance(method.chat_id, int) else 1
            msg = Message(
                message_id=self._next_message_id,
                date=datetime(2026, 12, 10, 6, 0, tzinfo=UTC),
                chat=Chat(id=chat_id, type="private"),
                text=method.text,
            )
            return cast(_TelegramT, msg)
        if isinstance(method, EditMessageText):
            self.edited_messages.append(method)
            return cast(_TelegramT, True)
        if isinstance(method, AnswerCallbackQuery):
            self.answered_callbacks.append(method)
            return cast(_TelegramT, True)
        return cast(_TelegramT, True)

    async def stream_content(
        self,
        url: str,
        headers: dict[str, object] | None = None,
        *_args: object,
        **_kwargs: object,
    ) -> AsyncGenerator[bytes, None]:
        del url, headers
        empty: tuple[bytes, ...] = ()
        for chunk in empty:
            yield chunk

    async def close(self) -> None:
        return None


class InMemoryTaskDispatcher:
    """Диспетчер фоновых задач поверх локального taskiq.InMemoryBroker."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        clock: MutableClock,
        channel: FakeChannelAdapter,
        *,
        base_url: str,
    ) -> None:
        self.broker = InMemoryBroker(await_inplace=True)
        self.scheduled_reminders: list[tuple[OccurrenceId, datetime]] = []
        self.scheduled_windows: list[tuple[OccurrenceId, datetime]] = []
        self.scheduled_sla: list[tuple[ConsultationId, datetime]] = []
        self._uow_factory = uow_factory
        self._clock = clock
        self._channel = channel
        self._base_url = base_url

        @self.broker.task
        async def deliver_outbox_task(raw_outbox_id: str) -> str:
            res = await deliver_outbox_item(
                self._uow_factory,
                self._clock,
                self._channel,
                OutboxId(UUID(raw_outbox_id)),
                base_url=self._base_url,
                dispatcher=self,
            )
            return res.outcome

        self._deliver_outbox_task = deliver_outbox_task

    async def enqueue_deliver_outbox(self, outbox_id: OutboxId) -> None:
        await self._deliver_outbox_task.kiq(str(outbox_id))

    async def enqueue_materialize_reminders(self) -> None:
        return None

    async def enqueue_send_reminder(self, occurrence_id: OccurrenceId) -> None:
        await dispatch_due_reminder(
            self._uow_factory,
            self._clock,
            occurrence_id,
            base_url=self._base_url,
            dispatcher=self,
        )

    async def enqueue_close_window(self, occurrence_id: OccurrenceId) -> None:
        await close_expired_window(
            self._uow_factory,
            self._clock,
            occurrence_id,
            base_url=self._base_url,
            dispatcher=self,
        )

    async def enqueue_check_consultation_sla(self, consultation_id: ConsultationId) -> None:
        del consultation_id

    async def enqueue_llm_artifact(self, artifact_id: LlmArtifactId) -> None:
        del artifact_id

    async def schedule_send_reminder(self, occurrence_id: OccurrenceId, run_at: datetime) -> None:
        self.scheduled_reminders.append((occurrence_id, run_at))

    async def schedule_close_window(self, occurrence_id: OccurrenceId, run_at: datetime) -> None:
        self.scheduled_windows.append((occurrence_id, run_at))

    async def schedule_consultation_sla(
        self, consultation_id: ConsultationId, run_at: datetime
    ) -> None:
        self.scheduled_sla.append((consultation_id, run_at))


class _StubDoctorBinder:
    def __init__(self, valid_token: str, doctor_id: DoctorId, doctor_name: str) -> None:
        self._valid_token = valid_token
        self._doctor_id = doctor_id
        self._doctor_name = doctor_name
        self.bound_chats: list[int] = []

    async def bind_doctor_telegram(
        self, *, raw_token: str, telegram_chat_id: int
    ) -> DoctorBindResult:
        if raw_token == self._valid_token:
            self.bound_chats.append(telegram_chat_id)
            return DoctorBindResult(True, self._doctor_id, self._doctor_name)
        return DoctorBindResult(False)


class _FailingCommitUoW:
    def __init__(self, inner: UnitOfWork) -> None:
        self._inner = inner

    @property
    def session(self) -> AsyncSession:
        return self._inner.session

    async def __aenter__(self) -> _FailingCommitUoW:
        await self._inner.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._inner.__aexit__(exc_type, exc, tb)

    async def flush(self) -> None:
        await self._inner.flush()

    async def commit(self) -> None:
        await self._inner.rollback()
        raise RuntimeError("simulated db commit failure")

    async def rollback(self) -> None:
        await self._inner.rollback()


class _FailingCommitUoWFactory:
    def __init__(self, inner_factory: UnitOfWorkFactory) -> None:
        self._inner_factory = inner_factory

    def __call__(self) -> _FailingCommitUoW:
        return _FailingCommitUoW(self._inner_factory())


class _BotDriver:
    def __init__(
        self,
        dp: Dispatcher,
        bot: Bot,
        session: FakeBotSession,
        clock: MutableClock,
    ) -> None:
        self._dp = dp
        self._bot = bot
        self.session = session
        self._clock = clock
        self._update_id = 1

    def _next_id(self) -> int:
        uid = self._update_id
        self._update_id += 1
        return uid

    async def send_text(self, user_id: int, text: str) -> str:
        before = len(self.session.sent_messages)
        uid = self._next_id()
        update = Update(
            update_id=uid,
            message=Message(
                message_id=uid,
                date=self._clock.now(),
                chat=Chat(id=user_id, type="private"),
                from_user=User(id=user_id, is_bot=False, first_name="User"),
                text=text,
            ),
        )
        await self._dp.feed_update(self._bot, update)
        assert len(self.session.sent_messages) > before
        return self.session.sent_messages[-1].text

    async def send_photo(self, user_id: int, file_id: str, *, caption: str | None = None) -> str:
        before = len(self.session.sent_messages)
        uid = self._next_id()
        update = Update(
            update_id=uid,
            message=Message(
                message_id=uid,
                date=self._clock.now(),
                chat=Chat(id=user_id, type="private"),
                from_user=User(id=user_id, is_bot=False, first_name="User"),
                photo=[
                    PhotoSize(
                        file_id=file_id,
                        file_unique_id=f"uniq-{file_id}",
                        width=640,
                        height=480,
                    )
                ],
                caption=caption,
            ),
        )
        await self._dp.feed_update(self._bot, update)
        assert len(self.session.sent_messages) > before
        return self.session.sent_messages[-1].text

    async def click(
        self, user_id: int, data: str, *, chat_id: int | None = None
    ) -> tuple[str | None, str | None]:
        before_sent = len(self.session.sent_messages)
        before_edit = len(self.session.edited_messages)
        uid = self._next_id()
        target_chat = user_id if chat_id is None else chat_id
        update = Update(
            update_id=uid,
            callback_query=CallbackQuery(
                id=f"cb-{uid}",
                from_user=User(id=user_id, is_bot=False, first_name="User"),
                chat_instance=f"ci-{target_chat}",
                data=data,
                message=Message(
                    message_id=50,
                    date=self._clock.now(),
                    chat=Chat(id=target_chat, type="private"),
                    text="inline-source",
                ),
            ),
        )
        await self._dp.feed_update(self._bot, update)
        sent = (
            self.session.sent_messages[-1].text
            if len(self.session.sent_messages) > before_sent
            else None
        )
        edited = (
            self.session.edited_messages[-1].text
            if len(self.session.edited_messages) > before_edit
            else None
        )
        return (sent, edited)


async def _create_doctor(
    uow_factory: UnitOfWorkFactory,
    clock: MutableClock,
    *,
    name: str,
    chat_id: int,
) -> DoctorId:
    doctor_id = DoctorId(uuid4())
    async with uow_factory() as uow:
        uow.session.add(
            Doctor(
                id=doctor_id,
                name=name,
                email=f"doc-{doctor_id.hex[:8]}@example.test",
                password_hash="argon2id$synthetic",
                telegram_chat_id=chat_id,
                is_active=True,
                created_at=clock.now(),
            )
        )
        await uow.commit()
    return doctor_id


async def _run_onboarding_and_doctor_bind(
    driver: _BotDriver,
    uow_factory: UnitOfWorkFactory,
    *,
    raw_token: str,
    patient_id: PatientId,
) -> None:
    bind_ok = await driver.send_text(DOCTOR_CHAT_ID, "/start doc_valid-doc-token")
    assert "Врач Карпов А.Н." in bind_ok
    assert await driver.send_text(DOCTOR_CHAT_ID, "/start doc_wrong-token") == t(
        "doctor_bind_invalid"
    )
    assert await driver.send_text(PATIENT_TG_ID, "/start invalid-invite-xyz") == t(
        "onboarding_invalid_invite"
    )

    welcome = await driver.send_text(PATIENT_TG_ID, f"/start {raw_token}")
    assert PATIENT_DISPLAY_NAME in welcome
    assert t("onboarding_disclaimer") in welcome
    assert t("onboarding_telegram_warning") in welcome

    sent_reject, _ = await driver.click(PATIENT_TG_ID, "c:ok")
    assert sent_reject == t("onboarding_consent_required")

    _, edit_rem = await driver.click(PATIENT_TG_ID, "c:rem")
    assert edit_rem is not None
    _, edit_doc = await driver.click(PATIENT_TG_ID, "c:doc")
    assert edit_doc is not None
    sent_done, _ = await driver.click(PATIENT_TG_ID, "c:ok")
    assert sent_done == t("onboarding_complete")

    async with uow_factory() as uow:
        pat = await uow.session.get(Patient, patient_id)
        assert pat is not None and pat.status == "active"
        consent_cnt = await uow.session.scalar(
            select(func.count(Consent.id)).where(Consent.patient_id == patient_id)
        )
        assert consent_cnt == 2


async def _run_reminders_settings_and_miss_streak(
    driver: _BotDriver,
    uow_factory: UnitOfWorkFactory,
    clock: MutableClock,
    channel: FakeChannelAdapter,
    task_dispatcher: InMemoryTaskDispatcher,
    *,
    patient_id: PatientId,
    doctor_id: DoctorId,
) -> None:
    await materialize_all(uow_factory, clock, horizon_days=3, dispatcher=task_dispatcher)
    async with uow_factory() as uow:
        occs = [
            (OccurrenceId(occ_id), due_at, window_end)
            for occ_id, due_at, window_end in (
                await uow.session.execute(
                    select(
                        ReminderOccurrence.id,
                        ReminderOccurrence.due_at,
                        ReminderOccurrence.window_end,
                    )
                    .where(ReminderOccurrence.patient_id == patient_id)
                    .order_by(ReminderOccurrence.due_at.asc())
                )
            ).all()
        ]
    assert len(occs) >= 4

    occ0_id, occ0_due_at, _ = occs[0]
    clock.set(occ0_due_at)
    await dispatch_due_reminder(
        uow_factory, clock, occ0_id, base_url=BASE_URL, dispatcher=task_dispatcher
    )
    patient_msgs = [m for m in channel.sent if m.chat_id == PATIENT_TG_ID]
    assert len(patient_msgs) == 1
    assert "обезболивающего" not in patient_msgs[-1].message.text

    taken_cb = f"r:{occ0_id.hex}:t"
    sent_taken, _ = await driver.click(PATIENT_TG_ID, taken_cb)
    assert sent_taken == t("reminder_marked_taken")
    sent_replay, _ = await driver.click(PATIENT_TG_ID, taken_cb)
    assert sent_replay == t("reminder_already_closed")

    async with uow_factory() as uow:
        ev_count = await uow.session.scalar(
            select(func.count(AdherenceEvent.id)).where(AdherenceEvent.occurrence_id == occ0_id)
        )
        assert ev_count == 1

    settings_text = await driver.send_text(PATIENT_TG_ID, "/settings")
    assert "выключено" in settings_text
    med_updated, _ = await driver.click(PATIENT_TG_ID, "s:med:1")
    assert med_updated == t("settings_med_names_updated", status="включён")
    _, qh_menu = await driver.click(PATIENT_TG_ID, "s:qh")
    assert qh_menu is not None and t("settings_quiet_prompt") in qh_menu
    _, qh_preset = await driver.click(PATIENT_TG_ID, "s:q:2208")
    assert qh_preset == t("settings_quiet_updated", quiet_hours="22:00-08:00")
    _, tz_menu = await driver.click(PATIENT_TG_ID, "s:tz")
    assert tz_menu is not None and t("settings_tz_prompt") in tz_menu
    _, tz_done = await driver.click(PATIENT_TG_ID, "s:t:0")
    assert tz_done is not None and "Москва" in tz_done
    plan_text = await driver.send_text(PATIENT_TG_ID, "/plan")
    assert "обезболивающего" in plan_text

    # Проверка выбора причины пропуска, идемпотентности и перехода к побочному эффекту
    assert len(occs) >= 5
    occ_skip_id, occ_skip_due, _ = occs[4]
    clock.set(occ_skip_due)
    await dispatch_due_reminder(
        uow_factory, clock, occ_skip_id, base_url=BASE_URL, dispatcher=task_dispatcher
    )
    skip_sent, _ = await driver.click(PATIENT_TG_ID, f"r:{occ_skip_id.hex}:s")
    assert skip_sent is not None and t("skip_reason_prompt") in skip_sent
    _, se_edit = await driver.click(PATIENT_TG_ID, f"sr:{occ_skip_id.hex}:s")
    assert se_edit == t("skip_reason_side_effect_followup")
    _, dup_edit = await driver.click(PATIENT_TG_ID, f"sr:{occ_skip_id.hex}:f")
    assert dup_edit == t("skip_reason_saved", reason_label=t("btn_skip_forgot"))
    async with uow_factory() as uow:
        sr_cnt = await uow.session.scalar(
            select(func.count(EventLog.id)).where(
                EventLog.type == "skip_reason_recorded",
            )
        )
        assert sr_cnt == 1
    fu_sent, _ = await driver.click(PATIENT_TG_ID, f"sf:{occ_skip_id.hex}:c")
    assert fu_sent is not None
    assert await driver.send_text(PATIENT_TG_ID, "Отмена") == t("action_cancelled")
    async with uow_factory() as uow:
        assert await uow.session.get(DialogState, patient_id) is None

    for idx, (occ_id, due_at, window_end) in enumerate(occs[1:4], start=1):
        clock.set(due_at)
        await dispatch_due_reminder(
            uow_factory,
            clock,
            occ_id,
            base_url=BASE_URL,
            dispatcher=task_dispatcher,
        )
        clock.set(window_end + timedelta(seconds=1))
        await close_expired_window(
            uow_factory,
            clock,
            occ_id,
            base_url=BASE_URL,
            dispatcher=task_dispatcher,
        )
        if idx == 2:
            assert any(
                m.chat_id == PATIENT_TG_ID and "пропущенн" in m.message.text for m in channel.sent
            )

    async with uow_factory() as uow:
        esc = await uow.session.scalar(
            select(Escalation).where(
                Escalation.patient_id == patient_id, Escalation.reason == "miss_streak"
            )
        )
        assert esc is not None and esc.status == "open"
        esc_id = EscalationId(esc.id)

    ack_cb = f"e:{esc_id.hex}:a"
    assert any(
        m.chat_id == DOCTOR_CHAT_ID
        and any(btn.callback_data == ack_cb for row in m.message.buttons for btn in row)
        for m in channel.sent
    )

    forb_patient, _ = await driver.click(PATIENT_TG_ID, ack_cb)
    assert forb_patient == t("doctor_alert_forbidden")
    forb_foreign, _ = await driver.click(FOREIGN_DOCTOR_CHAT_ID, ack_cb)
    assert forb_foreign == t("doctor_alert_forbidden")

    acked_reply, _ = await driver.click(DOCTOR_CHAT_ID, ack_cb)
    assert acked_reply == t("doctor_alert_acked")

    async with uow_factory() as uow:
        esc_after = await uow.session.get(Escalation, esc_id)
        assert esc_after is not None and esc_after.status == "ack"
        audit_cnt = await uow.session.scalar(
            select(func.count(DoctorAudit.id)).where(
                DoctorAudit.doctor_id == doctor_id,
                DoctorAudit.action == "ack_escalation",
                DoctorAudit.entity_id == esc_id,
            )
        )
        assert audit_cnt == 1


async def _run_triage_metrics_and_faq(
    driver: _BotDriver,
    uow_factory: UnitOfWorkFactory,
    *,
    patient_id: PatientId,
) -> None:
    await driver.send_text(PATIENT_TG_ID, "/checkin")
    await driver.click(PATIENT_TG_ID, "q:0:9")
    await driver.send_text(PATIENT_TG_ID, "39.0")
    await driver.click(PATIENT_TG_ID, "q:2:2")
    urgent_reply, _ = await driver.click(PATIENT_TG_ID, "q:3:2")
    assert urgent_reply == t("urgent_bleeding")
    assert "103" in urgent_reply and "112" in urgent_reply

    await driver.send_text(PATIENT_TG_ID, "/checkin")
    preempt_reply = await driver.send_text(PATIENT_TG_ID, "Боль в груди")
    assert preempt_reply == t("urgent_chest_pain")
    assert "103" in preempt_reply and "112" in preempt_reply

    async with uow_factory() as uow:
        assert await uow.session.get(DialogState, patient_id) is None
        urgent_cnt = await uow.session.scalar(
            select(func.count(TriageSession.id)).where(
                TriageSession.patient_id == patient_id, TriageSession.level == "urgent"
            )
        )
        red_flag_esc_cnt = await uow.session.scalar(
            select(func.count(Escalation.id)).where(
                Escalation.patient_id == patient_id, Escalation.reason == "red_flag"
            )
        )
        assert urgent_cnt == 2
        assert red_flag_esc_cnt == 2

    await driver.send_text(PATIENT_TG_ID, "/visit")
    await driver.click(PATIENT_TG_ID, "q:0:1")
    await driver.send_text(PATIENT_TG_ID, "36.6")
    await driver.click(PATIENT_TG_ID, "q:2:0")
    visit_reply, _ = await driver.click(PATIENT_TG_ID, "q:3:0")
    assert visit_reply is not None and t("ok_default") in visit_reply

    async with uow_factory() as uow:
        visit_ok = await uow.session.scalar(
            select(func.count(TriageSession.id)).where(
                TriageSession.patient_id == patient_id,
                TriageSession.trigger == "button",
                TriageSession.level == "ok",
            )
        )
        assert visit_ok == 1

    await driver.send_text(PATIENT_TG_ID, "/metrics")
    prompt_metric, _ = await driver.click(PATIENT_TG_ID, "m:0")
    assert prompt_metric is not None and "Температура тела" in prompt_metric
    bad_metric = await driver.send_text(PATIENT_TG_ID, "99.0")
    assert "вне допустимого диапазона" in bad_metric
    ok_metric = await driver.send_text(PATIENT_TG_ID, "36.7")
    assert "36.7" in ok_metric

    async with uow_factory() as uow:
        metric_cnt = await uow.session.scalar(
            select(func.count(MetricEntry.id)).where(
                MetricEntry.patient_id == patient_id, MetricEntry.metric_key == "body_temp"
            )
        )
        assert metric_cnt == 1

    await driver.send_text(PATIENT_TG_ID, "/faq")
    faq_entry, _ = await driver.click(PATIENT_TG_ID, "f:0")
    assert faq_entry is not None and "пропуске" in faq_entry.lower()

    progress_txt = await driver.send_text(PATIENT_TG_ID, "/progress")
    assert t("progress_header") in progress_txt
    assert "Температура тела" in progress_txt


async def _run_consultation_and_attachments(
    driver: _BotDriver,
    uow_factory: UnitOfWorkFactory,
    clock: MutableClock,
    channel: FakeChannelAdapter,
    task_dispatcher: InMemoryTaskDispatcher,
    storage: AttachmentStorage,
    tmp_path: Path,
    *,
    patient_id: PatientId,
    doctor_id: DoctorId,
    foreign_doctor_id: DoctorId,
) -> ConsultationId:
    ask_prompt = await driver.send_text(PATIENT_TG_ID, "/ask")
    assert ask_prompt == t("consultation_prompt")
    asked_at = clock.now()
    created_reply = await driver.send_text(PATIENT_TG_ID, "Подскажите, когда снимать швы?")
    assert created_reply == t("consultation_created")

    async with uow_factory() as uow:
        cons = await uow.session.scalar(
            select(Consultation).where(Consultation.patient_id == patient_id)
        )
        assert cons is not None
        assert cons.status == "queued"
        assert cons.sla_deadline_at == asked_at + timedelta(hours=4)
        cons_id = ConsultationId(cons.id)

    assert any(
        m.chat_id == DOCTOR_CHAT_ID
        and t("alert_consultation_button") in m.message.text
        and f"/consultations?consultation_id={cons_id}" in m.message.text
        for m in channel.sent
    )

    assert await driver.send_photo(PATIENT_TG_ID, "jpg-1") == t("consultation_attachment_saved")
    assert await driver.send_photo(PATIENT_TG_ID, "bad-1") == t("consultation_attachment_invalid")
    assert await driver.send_photo(PATIENT_TG_ID, "jpg-2") == t("consultation_attachment_saved")

    # Проверяем удаление сохранённого файла на диске при откате транзакции БД
    files_before = _list_files(tmp_path)
    failing_uow = cast(UnitOfWorkFactory, _FailingCommitUoWFactory(uow_factory))
    with pytest.raises(RuntimeError, match="simulated db commit failure"):
        await add_patient_message(
            failing_uow,
            clock,
            patient_id=patient_id,
            consultation_id=cons_id,
            body="rollback check",
            attachment=AttachmentInput(VALID_JPEG_BYTES, "image/jpeg"),
            storage=storage,
        )
    assert _list_files(tmp_path) == files_before

    assert await driver.send_photo(PATIENT_TG_ID, "jpg-3") == t("consultation_attachment_saved")
    assert await driver.send_photo(PATIENT_TG_ID, "jpg-4") == t("consultation_attachment_limit")

    async with uow_factory() as uow:
        att_cnt = await uow.session.scalar(select(func.count(ConsultationAttachment.id)))
        assert att_cnt == 3
    assert len(_list_files(tmp_path)) == 3

    with pytest.raises(NotFoundError):
        await add_doctor_reply(
            uow_factory, clock, doctor_id=foreign_doctor_id, consultation_id=cons_id, body="чужой"
        )
    with pytest.raises(NotFoundError):
        await close_consultation(
            uow_factory,
            clock,
            doctor_id=foreign_doctor_id,
            consultation_id=cons_id,
            outcome="remote_resolved",
        )

    clock.advance(timedelta(minutes=15))
    reply_res = await add_doctor_reply(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        consultation_id=cons_id,
        body="Снятие швов запланировано через 7 дней.",
        dispatcher=task_dispatcher,
    )
    assert reply_res.status == "answered"
    assert reply_res.first_response_at == clock.now()
    assert any(
        m.chat_id == PATIENT_TG_ID and "через 7 дней" in m.message.text for m in channel.sent
    )

    followup_res = await add_patient_message(
        uow_factory,
        clock,
        patient_id=patient_id,
        consultation_id=cons_id,
        body="Спасибо, запишусь на приём.",
    )
    assert followup_res.status == "in_progress"
    async with uow_factory() as uow:
        cons_reopened = await uow.session.get(Consultation, cons_id)
        assert cons_reopened is not None and cons_reopened.status == "in_progress"

    close_res = await close_consultation(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        consultation_id=cons_id,
        outcome="remote_resolved",
        dispatcher=task_dispatcher,
    )
    assert close_res.status == "closed" and close_res.changed is True
    assert any(
        m.chat_id == PATIENT_TG_ID and "решено дистанционно" in m.message.text for m in channel.sent
    )
    replay_close = await close_consultation(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        consultation_id=cons_id,
        outcome="remote_resolved",
    )
    assert replay_close.status == "closed" and replay_close.changed is False

    with pytest.raises(InvalidStateTransitionError):
        await close_consultation(
            uow_factory,
            clock,
            doctor_id=doctor_id,
            consultation_id=cons_id,
            outcome="visit_required",
        )
    with pytest.raises(InvalidStateTransitionError):
        await add_patient_message(
            uow_factory,
            clock,
            patient_id=patient_id,
            consultation_id=cons_id,
            body="после закрытия",
        )
    return cons_id


async def test_full_patient_journey_end_to_end(
    uow_factory: UnitOfWorkFactory,
    tmp_path: Path,
) -> None:
    clock = MutableClock(datetime(2026, 12, 10, 5, 0, tzinfo=UTC))
    doctor_id = await _create_doctor(
        uow_factory, clock, name="Врач Карпов А.Н.", chat_id=DOCTOR_CHAT_ID
    )
    foreign_doctor_id = await _create_doctor(
        uow_factory, clock, name="Врач Захарова О.Д.", chat_id=FOREIGN_DOCTOR_CHAT_ID
    )

    invited = await create_patient_and_invite(
        uow_factory, clock, doctor_id=doctor_id, display_name=PATIENT_DISPLAY_NAME
    )
    spec = load_protocol_file(PROTOCOLS_DIR / "post_op_recovery.yaml")
    await create_plan_version(
        uow_factory,
        clock,
        CreatePlanVersionCommand(doctor_id=doctor_id, patient_id=invited.patient_id, spec=spec),
    )

    channel = FakeChannelAdapter()
    storage = AttachmentStorage(tmp_path)
    task_dispatcher = InMemoryTaskDispatcher(uow_factory, clock, channel, base_url=BASE_URL)
    binder = _StubDoctorBinder("valid-doc-token", doctor_id, "Врач Карпов А.Н.")
    photo_blobs: dict[str, bytes] = {
        "jpg-1": VALID_JPEG_BYTES,
        "jpg-2": VALID_JPEG_BYTES,
        "jpg-3": VALID_JPEG_BYTES,
        "jpg-4": VALID_JPEG_BYTES,
        "bad-1": b"not-a-valid-image-payload",
    }

    async def fake_downloader(bot: Bot, file_id: str) -> bytes:
        del bot
        return photo_blobs[file_id]

    dp = create_dispatcher(
        uow_factory=uow_factory,
        clock=clock,
        dispatcher=task_dispatcher,
        storage=storage,
        settings=Settings(app_base_url=BASE_URL),
        doctor_binder=binder,
        photo_downloader=fake_downloader,
    )
    bot_session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=bot_session)
    driver = _BotDriver(dp, bot, bot_session, clock)

    try:
        await _run_onboarding_and_doctor_bind(
            driver, uow_factory, raw_token=invited.raw_token, patient_id=invited.patient_id
        )
        await _run_reminders_settings_and_miss_streak(
            driver,
            uow_factory,
            clock,
            channel,
            task_dispatcher,
            patient_id=invited.patient_id,
            doctor_id=doctor_id,
        )
        await _run_triage_metrics_and_faq(driver, uow_factory, patient_id=invited.patient_id)
        await _run_consultation_and_attachments(
            driver,
            uow_factory,
            clock,
            channel,
            task_dispatcher,
            storage,
            tmp_path,
            patient_id=invited.patient_id,
            doctor_id=doctor_id,
            foreign_doctor_id=foreign_doctor_id,
        )

        overview = await get_doctor_overview(uow_factory, clock, doctor_id=doctor_id, days=30)
        assert overview.overview.adherence_rate is not None
        assert overview.overview.remote_resolution_rate is not None
        assert overview.overview.avg_first_response_min == pytest.approx(15.0)
        assert overview.escalations_by_reason.get("miss_streak", 0) >= 1
        assert overview.escalations_by_reason.get("red_flag", 0) >= 2

        summary = await get_patient_summary(
            uow_factory, clock, doctor_id=doctor_id, patient_id=invited.patient_id, days=30
        )
        assert summary.taken >= 1 and summary.missed >= 3
        assert len(summary.recent_triage) >= 3 and len(summary.recent_metrics) >= 1
        with pytest.raises(NotFoundError):
            await get_patient_summary(
                uow_factory,
                clock,
                doctor_id=foreign_doctor_id,
                patient_id=invited.patient_id,
                days=30,
            )

        for bad_days in (0, 366, True):
            with pytest.raises(ValidationError):
                await get_doctor_overview(uow_factory, clock, doctor_id=doctor_id, days=bad_days)
            with pytest.raises(ValidationError):
                await get_patient_summary(
                    uow_factory,
                    clock,
                    doctor_id=doctor_id,
                    patient_id=invited.patient_id,
                    days=bad_days,
                )
            with pytest.raises(ValidationError):
                await export_anonymized_csv(uow_factory, clock, doctor_id=doctor_id, days=bad_days)

        csv_text = await export_anonymized_csv(uow_factory, clock, doctor_id=doctor_id, days=30)
        csv_rows = list(csv.reader(io.StringIO(csv_text)))
        assert len(csv_rows) >= 2
        assert len(csv_rows[0]) == 15
        assert tuple(csv_rows[0]) == CSV_HEADERS
        assert str(invited.patient_pseudo_id) in csv_text
        assert str(invited.patient_id) not in csv_text
        assert PATIENT_DISPLAY_NAME not in csv_text
        assert str(PATIENT_TG_ID) not in csv_text

        v2 = await create_plan_version(
            uow_factory,
            clock,
            CreatePlanVersionCommand(
                doctor_id=doctor_id,
                patient_id=invited.patient_id,
                spec=spec,
                change_note="Обновление схемы",
            ),
            dispatcher=task_dispatcher,
        )
        assert v2.version_number == 2 and v2.cancelled_occurrences >= 1
        assert any(
            m.chat_id == PATIENT_TG_ID and "версия 2" in m.message.text for m in channel.sent
        )

        premature_del, _ = await driver.click(PATIENT_TG_ID, "p:del_ok")
        assert premature_del == t("action_cancelled")

        assert await driver.send_text(PATIENT_TG_ID, "/delete") == t("delete_confirm_step1")
        step2_text, _ = await driver.click(PATIENT_TG_ID, "p:del_step2")
        assert step2_text == t("delete_confirm_step2")
        del_done, _ = await driver.click(PATIENT_TG_ID, "p:del_ok")
        assert del_done == t("delete_completed")

        async with uow_factory() as uow:
            pat = await uow.session.get(Patient, invited.patient_id)
            assert pat is not None
            assert pat.display_name == DELETED_PATIENT_DISPLAY_NAME
            assert pat.telegram_user_id is None
            assert pat.status == "withdrawn"
            assert pat.deleted_at is not None
            assert await uow.session.scalar(select(func.count(ConsultationMessage.id))) == 0
            assert await uow.session.scalar(select(func.count(ConsultationAttachment.id))) == 0
            ev_cnt = await uow.session.scalar(
                select(func.count(EventLog.id)).where(
                    EventLog.patient_pseudo_id == invited.patient_pseudo_id
                )
            )
            assert (ev_cnt or 0) >= 5
        assert _list_files(tmp_path) == set()
    finally:
        await task_dispatcher.broker.shutdown()
        await bot.session.close()
