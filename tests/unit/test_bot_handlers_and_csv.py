from __future__ import annotations

import ast
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TypeVar, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import redis.asyncio as aioredis
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    SendMessage,
    SetMyCommands,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    InlineKeyboardMarkup,
    Message,
    PhotoSize,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
    User,
)
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

import application.dialog.service as dialog_service
from application.auth import DoctorTelegramBinder, RedisAuthStore
from application.consultations import add_patient_message, open_consultation
from application.dialog import (
    DialogReply,
    DoctorBindResult,
    _checkin_helpers as checkin_helpers,
    apply_quiet_hours_preset,
    apply_timezone_selection,
    flows as dialog_flows,
    get_patient_progress_text,
    get_pause_prompt,
    get_quiet_hours_menu_reply,
    get_settings_reply,
    get_timezone_menu_reply,
    handle_checkin_callback,
    handle_checkin_text,
    handle_consent_action,
    handle_consent_manage_action,
    handle_consultation_confirm,
    handle_consultation_photo,
    handle_custom_quiet_hours_text,
    handle_metric_value_text,
    handle_red_flag_preemption,
    handle_reminder_callback_reply,
    handle_skip_followup_callback,
    handle_skip_reason_callback,
    select_checkin_callback,
    select_metric_callback,
    start_checkin_flow,
    start_custom_quiet_hours_flow,
)
from application.escalations import create_escalation_in_tx
from application.maintenance import (
    LLM_SWEEP_GRACE_SECONDS as APP_LLM_SWEEP_GRACE_SECONDS,
    CleanupSummary as AppCleanupSummary,
    SweepSummary as AppSweepSummary,
    run_cleanup_and_retention as app_run_cleanup_and_retention,
    sweep_pending_work_once as app_sweep_pending_work_once,
)
from application.metrics import export_anonymized_csv, neutralize_csv_cell
from application.ports import InlineButton
from application.reminders import RecordActionResult, record_patient_action
from application.reminders._helpers import build_reminder_message
from application.triage._helpers import validate_checkin_answers
from application.uow import UnitOfWorkFactory
from bot import main as bot_main, middlewares as bot_middlewares
from bot.handlers import (
    ROUTER_ORDER,
    _common as handlers_common,
    build_default_routers,
    checkin as checkin_handler,
    consultation as consultation_handler,
    menu as menu_handler,
    metrics as metrics_handler,
    red_flag_guard as red_flag_handler,
    reminders as reminders_handler,
    settings as settings_handler,
    settings_text as settings_text_handler,
    start as start_handler,
)
from bot.keyboards import (
    CANCEL_TEXT,
    MENU_BUTTON_TEXTS,
    build_reply_markup,
    delete_step1_keyboard,
    patient_menu_keyboard,
    remove_menu_keyboard,
    stop_confirm_keyboard,
)
from bot.main import (
    BOT_COMMANDS,
    _resolve_doctor_binder,
    create_dispatcher,
    register_bot_commands,
)
from domain.errors import ValidationError
from domain.escalation import EscalationReason
from domain.ids import (
    CheckinDefId,
    ConsultationId,
    DoctorId,
    LlmArtifactId,
    OccurrenceId,
    OutboxId,
    PatientId,
    PatientPseudoId,
)
from domain.protocol.schema import ConditionSource, QuestionSpec, QuestionType, TriageLevel
from i18n import t
from infrastructure.clock import MutableClock
from infrastructure.config import Settings
from infrastructure.db import models as db_models
from infrastructure.storage import AttachmentStorage
from worker import _maintenance as worker_maintenance, tasks as worker_tasks
from worker.scheduler import broker as worker_broker, schedule_source as worker_schedule_source

PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
HANDLERS_DIR: Path = PROJECT_ROOT / "src" / "bot" / "handlers"
APPLICATION_DIR: Path = PROJECT_ROOT / "src" / "application"
MAX_HANDLER_FUNCTION_LINES: int = 25

_TelegramT = TypeVar("_TelegramT")


class _StubTaskDispatcher:
    async def enqueue_deliver_outbox(self, outbox_id: OutboxId) -> None:
        del outbox_id

    async def enqueue_materialize_reminders(self) -> None:
        return None

    async def enqueue_send_reminder(self, occurrence_id: OccurrenceId) -> None:
        del occurrence_id

    async def enqueue_close_window(self, occurrence_id: OccurrenceId) -> None:
        del occurrence_id

    async def enqueue_check_consultation_sla(self, consultation_id: ConsultationId) -> None:
        del consultation_id

    async def enqueue_llm_artifact(self, artifact_id: LlmArtifactId) -> None:
        del artifact_id

    async def schedule_send_reminder(self, occurrence_id: OccurrenceId, run_at: datetime) -> None:
        del occurrence_id, run_at

    async def schedule_close_window(self, occurrence_id: OccurrenceId, run_at: datetime) -> None:
        del occurrence_id, run_at

    async def schedule_consultation_sla(
        self, consultation_id: ConsultationId, run_at: datetime
    ) -> None:
        del consultation_id, run_at


class _FakeSession:
    def __init__(self, scalar_results: list[object]) -> None:
        self._scalar_results = list(scalar_results)
        self.executed: list[object] = []

    async def get(self, model: object, pk: object) -> object:
        del model, pk
        return None

    async def scalar(self, statement: object) -> object:
        del statement
        if not self._scalar_results:
            return None
        return self._scalar_results.pop(0)

    async def execute(self, statement: object) -> None:
        self.executed.append(statement)


class _FakeUoW:
    def __init__(self, session: _FakeSession) -> None:
        self.session = session

    async def __aenter__(self) -> _FakeUoW:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        del exc_type, exc, tb

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class _FakeUoWFactory:
    def __init__(self, scalar_results: list[object]) -> None:
        self._session = _FakeSession(scalar_results)

    def __call__(self) -> _FakeUoW:
        return _FakeUoW(self._session)


class FakeBotSession(BaseSession):
    """Test aiogram session capturing outgoing API calls without network."""

    def __init__(self, *, fail_on_set_commands: bool = False) -> None:
        super().__init__()
        self.sent_messages: list[SendMessage] = []
        self.edited_messages: list[EditMessageText] = []
        self.answered_callbacks: list[AnswerCallbackQuery] = []
        self.set_commands: list[SetMyCommands] = []
        self._fail_on_set_commands = fail_on_set_commands
        self._next_message_id = 100

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[_TelegramT],
        *_args: object,
        **_kwargs: object,
    ) -> _TelegramT:
        del bot
        if isinstance(method, SetMyCommands):
            if self._fail_on_set_commands:
                raise RuntimeError("telegram network error")
            self.set_commands.append(method)
            return cast(_TelegramT, True)
        if isinstance(method, SendMessage):
            self.sent_messages.append(method)
            self._next_message_id += 1
            chat_id = int(method.chat_id) if isinstance(method.chat_id, int) else 1
            msg = Message(
                message_id=self._next_message_id,
                date=datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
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


def test_bot_handlers_ast_max_25_lines_per_function() -> None:
    handler_files = sorted(HANDLERS_DIR.glob("*.py"))
    assert len(handler_files) >= 10

    violations: list[str] = []
    for path in handler_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno is not None
                line_count = node.end_lineno - node.lineno + 1
                if line_count > MAX_HANDLER_FUNCTION_LINES:
                    violations.append(
                        f"{path.name}:{node.lineno} {node.name} has {line_count} lines "
                        f"(max {MAX_HANDLER_FUNCTION_LINES})"
                    )
    assert violations == [], "Handler function line limit exceeded:\n" + "\n".join(violations)


def test_layer_import_boundaries_handlers_and_application() -> None:
    handler_violations: list[str] = []
    for path in sorted(HANDLERS_DIR.glob("*.py")):
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        for lineno, mod in _collect_imports(path.read_text(encoding="utf-8"), rel):
            top = mod.split(".", 1)[0]
            if (
                top == "sqlalchemy"
                or mod == "infrastructure.db"
                or mod.startswith("infrastructure.db.")
            ):
                handler_violations.append(f"{rel}:{lineno}: forbidden import '{mod}'")
    assert handler_violations == [], "\n".join(handler_violations)

    app_violations: list[str] = []
    for path in sorted(APPLICATION_DIR.rglob("*.py")):
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        for lineno, mod in _collect_imports(path.read_text(encoding="utf-8"), rel):
            top = mod.split(".", 1)[0]
            if top in {"bot", "worker", "aiogram"}:
                app_violations.append(f"{rel}:{lineno}: forbidden import '{mod}'")
    assert app_violations == [], "\n".join(app_violations)


def test_create_dispatcher_repeatable_and_preserves_router_order(tmp_path: Path) -> None:
    uow_factory = cast(UnitOfWorkFactory, _FakeUoWFactory([]))
    clock = MutableClock(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings()

    dp1 = create_dispatcher(
        uow_factory=uow_factory,
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    dp2 = create_dispatcher(
        uow_factory=uow_factory,
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )

    assert [r.name for r in dp1.sub_routers] == list(ROUTER_ORDER)
    assert [r.name for r in dp2.sub_routers] == list(ROUTER_ORDER)
    assert dp1.sub_routers[0] is not dp2.sub_routers[0]


def test_build_reply_markup_validation_and_static_keyboards() -> None:
    assert build_reply_markup(()) is None
    assert build_reply_markup(((),)) is None

    markup = build_reply_markup(
        (
            (
                InlineButton(text=t("btn_taken"), callback_data="c:ok"),
                InlineButton(text="Кабинет", url="https://example.test/patient"),
            ),
        )
    )
    assert isinstance(markup, InlineKeyboardMarkup)
    assert len(markup.inline_keyboard) == 1
    assert len(markup.inline_keyboard[0]) == 2

    assert len(stop_confirm_keyboard().inline_keyboard) == 2
    assert len(delete_step1_keyboard().inline_keyboard) == 2

    for bad_cb in ("a" * 65, "я" * 33):
        forged = InlineButton(text="Кнопка", callback_data="c:ok")
        object.__setattr__(forged, "callback_data", bad_cb)
        with pytest.raises(ValidationError):
            build_reply_markup(((forged,),))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("=SUM(A1)", "'=SUM(A1)"),
        ("+1+1", "'+1+1"),
        ("-cmd", "'-cmd"),
        ("@A1", "'@A1"),
        ("\t=1", "'\t=1"),
        ("\r+1", "'\r+1"),
        ("  =1", "'  =1"),
        ("550e8400-e29b-41d4-a716-446655440000", "550e8400-e29b-41d4-a716-446655440000"),
        ("active", "active"),
        ("0.8500", "0.8500"),
        ("Пациент", "Пациент"),
        ("", ""),
    ],
)
def test_neutralize_csv_cell_guards_formula_injection(raw: str, expected: str) -> None:
    assert neutralize_csv_cell(raw) == expected
    if raw == "":
        assert neutralize_csv_cell("\n=1+1") == "'\n=1+1"
        assert neutralize_csv_cell("\n+cmd") == "'\n+cmd"


async def test_red_flag_guard_preempts_active_checkin_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = uuid4()
    pseudo_id = uuid4()
    fake_patient = SimpleNamespace(id=patient_id, pseudo_id=pseudo_id, status="active")
    # 1: InboundDedup insert returning update_id, 2: Patient select, 3: Doctor select
    uow_factory = cast(UnitOfWorkFactory, _FakeUoWFactory([7001, fake_patient, None]))
    clock = MutableClock(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings()

    checkin_mock = AsyncMock()
    free_text_mock = AsyncMock()
    preempt_mock = AsyncMock(return_value=t("urgent_chest_pain"))

    monkeypatch.setattr(
        red_flag_handler,
        "check_red_flag_text",
        AsyncMock(return_value=(True, "urgent_chest_pain")),
    )
    monkeypatch.setattr(red_flag_handler, "handle_red_flag_preemption", preempt_mock)
    monkeypatch.setattr(handlers_common, "has_active_flow", AsyncMock(return_value=True))
    monkeypatch.setattr(checkin_handler, "handle_checkin_text", checkin_mock)
    monkeypatch.setattr(consultation_handler, "handle_consultation_or_free_text", free_text_mock)

    dp = create_dispatcher(
        uow_factory=uow_factory,
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    try:
        update = Update(
            update_id=7001,
            message=Message(
                message_id=10,
                date=datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
                chat=Chat(id=555101, type="private"),
                from_user=User(id=555101, is_bot=False, first_name="Пациент"),
                text="Боль в груди",
            ),
        )
        await dp.feed_update(bot, update)
    finally:
        await bot.session.close()

    preempt_mock.assert_awaited_once()
    checkin_mock.assert_not_awaited()
    free_text_mock.assert_not_awaited()
    assert len(session.sent_messages) == 1
    reply_text = session.sent_messages[0].text
    assert reply_text == t("urgent_chest_pain")
    assert "103" in reply_text
    assert "112" in reply_text


async def test_red_flag_guard_preempts_photo_caption(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = uuid4()
    pseudo_id = uuid4()
    fake_patient = SimpleNamespace(id=patient_id, pseudo_id=pseudo_id, status="active")
    uow_factory = cast(UnitOfWorkFactory, _FakeUoWFactory([7002, fake_patient, None]))
    clock = MutableClock(datetime(2026, 12, 12, 12, 5, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings()

    photo_mock = AsyncMock()
    preempt_mock = AsyncMock(return_value=t("urgent_chest_pain"))

    monkeypatch.setattr(
        red_flag_handler,
        "check_red_flag_text",
        AsyncMock(return_value=(True, "urgent_chest_pain")),
    )
    monkeypatch.setattr(red_flag_handler, "handle_red_flag_preemption", preempt_mock)
    monkeypatch.setattr(consultation_handler, "handle_consultation_photo", photo_mock)

    dp = create_dispatcher(
        uow_factory=uow_factory,
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    try:
        update = Update(
            update_id=7002,
            message=Message(
                message_id=11,
                date=datetime(2026, 12, 12, 12, 5, tzinfo=UTC),
                chat=Chat(id=555102, type="private"),
                from_user=User(id=555102, is_bot=False, first_name="Пациент"),
                photo=[
                    PhotoSize(
                        file_id="rf-photo-1",
                        file_unique_id="rf-photo-uniq-1",
                        width=640,
                        height=480,
                    )
                ],
                caption="Боль в груди",
            ),
        )
        await dp.feed_update(bot, update)
    finally:
        await bot.session.close()

    preempt_mock.assert_awaited_once()
    photo_mock.assert_not_awaited()
    assert len(session.sent_messages) == 1
    reply_text = session.sent_messages[0].text
    assert reply_text == t("urgent_chest_pain")
    assert "103" in reply_text
    assert "112" in reply_text


async def test_handle_consent_action_rejects_paused_patient_without_state_change() -> None:
    class _FailOnUseUoWFactory:
        def __call__(self) -> object:
            raise AssertionError("UoW must not be opened for non-invited patient consent action")

    uow_factory = cast(UnitOfWorkFactory, _FailOnUseUoWFactory())
    clock = MutableClock(datetime(2026, 12, 12, 12, 10, tzinfo=UTC))
    patient_id = PatientId(uuid4())

    for action in ("rem", "doc", "ok", "no"):
        reply = await handle_consent_action(
            uow_factory,
            clock,
            patient_id=patient_id,
            patient_status="paused",
            action=action,
        )
        assert reply.text == t("onboarding_complete")


async def test_handle_red_flag_preemption_invited_patient_skips_free_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow_factory = cast(UnitOfWorkFactory, _FakeUoWFactory([]))
    clock = MutableClock(datetime(2026, 12, 12, 12, 15, tzinfo=UTC))
    patient_id = PatientId(uuid4())

    clear_mock = AsyncMock()
    free_text_mock = AsyncMock()
    monkeypatch.setattr(dialog_flows.ds, "clear_dialog_state", clear_mock)
    monkeypatch.setattr(dialog_flows.tri, "handle_free_text", free_text_mock)

    reply_text = await handle_red_flag_preemption(
        uow_factory,
        clock,
        patient_id=patient_id,
        patient_status="invited",
        text="Боль в груди",
        base_url="https://cabinet.example.test",
    )

    clear_mock.assert_awaited_once_with(uow_factory, patient_id=patient_id)
    free_text_mock.assert_not_awaited()
    assert reply_text == t("urgent_chest_pain")
    assert "103" in reply_text
    assert "112" in reply_text


async def test_delete_command_and_step2_allowed_for_withdrawn_patient(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = uuid4()
    pseudo_id = uuid4()
    fake_patient = SimpleNamespace(id=patient_id, pseudo_id=pseudo_id, status="withdrawn")
    # Update 1 (/delete): dedup, patient, doctor; Update 2 (p:del_step2): dedup, patient, doctor
    uow_factory = cast(
        UnitOfWorkFactory,
        _FakeUoWFactory([7003, fake_patient, None, 7004, fake_patient, None]),
    )
    clock = MutableClock(datetime(2026, 12, 12, 12, 20, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings()

    manage_mock = AsyncMock(
        return_value=settings_handler.DialogReply(text=t("delete_confirm_step2"))
    )
    monkeypatch.setattr(settings_handler, "handle_consent_manage_action", manage_mock)

    dp = create_dispatcher(
        uow_factory=uow_factory,
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    try:
        cmd_update = Update(
            update_id=7003,
            message=Message(
                message_id=12,
                date=datetime(2026, 12, 12, 12, 20, tzinfo=UTC),
                chat=Chat(id=555103, type="private"),
                from_user=User(id=555103, is_bot=False, first_name="Пациент"),
                text="/delete",
            ),
        )
        await dp.feed_update(bot, cmd_update)

        cb_update = Update(
            update_id=7004,
            callback_query=CallbackQuery(
                id="cb-7004",
                from_user=User(id=555103, is_bot=False, first_name="Пациент"),
                chat_instance="ci-555103",
                data="p:del_step2",
                message=Message(
                    message_id=13,
                    date=datetime(2026, 12, 12, 12, 20, tzinfo=UTC),
                    chat=Chat(id=555103, type="private"),
                    text="delete-step1",
                ),
            ),
        )
        await dp.feed_update(bot, cb_update)
    finally:
        await bot.session.close()

    assert len(session.sent_messages) == 2
    assert session.sent_messages[0].text == t("delete_confirm_step1")
    assert session.sent_messages[1].text == t("delete_confirm_step2")
    manage_mock.assert_awaited_once()


class _FakeScalarsResult:
    def __init__(self, items: list[object]) -> None:
        self._items = items

    def all(self) -> list[object]:
        return list(self._items)


class _FakeExecResult:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return list(self._rows)


class _MemorySession:
    def __init__(
        self,
        *,
        get_map: dict[tuple[type[object], object], object] | None = None,
        scalar_queue: list[object] | None = None,
        scalars_queue: list[list[object]] | None = None,
        execute_queue: list[list[object]] | None = None,
    ) -> None:
        self._get_map = dict(get_map or {})
        self._scalar_queue = list(scalar_queue or [])
        self._scalars_queue = list(scalars_queue or [])
        self._execute_queue = list(execute_queue or [])
        self.added: list[object] = []
        self.executed: list[object] = []
        self.committed = 0

    async def get(self, model: type[object], pk: object) -> object:
        return self._get_map.get((model, pk))

    async def scalar(self, stmt: object) -> object:
        del stmt
        return self._scalar_queue.pop(0) if self._scalar_queue else None

    async def scalars(self, stmt: object) -> _FakeScalarsResult:
        del stmt
        rows = self._scalars_queue.pop(0) if self._scalars_queue else []
        return _FakeScalarsResult(rows)

    async def execute(self, stmt: object) -> _FakeExecResult:
        self.executed.append(stmt)
        rows = self._execute_queue.pop(0) if self._execute_queue else []
        return _FakeExecResult(rows)

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.committed += 1

    async def rollback(self) -> None:
        return None


class _MemoryUoW:
    def __init__(self, session: _MemorySession) -> None:
        self.session = session

    async def __aenter__(self) -> _MemoryUoW:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        del exc_type, exc, tb

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()


class _MemoryUoWFactory:
    def __init__(self, session: _MemorySession) -> None:
        self._session = session

    def __call__(self) -> _MemoryUoW:
        return _MemoryUoW(self._session)


async def test_register_bot_commands_registers_13_commands_and_is_resilient() -> None:
    expected_cmds = [
        "plan",
        "checkin",
        "metrics",
        "visit",
        "progress",
        "faq",
        "ask",
        "settings",
        "pause",
        "cancel",
        "help",
        "stop",
        "delete",
    ]
    assert [c.command for c in BOT_COMMANDS] == expected_cmds

    ok_session = FakeBotSession()
    ok_bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=ok_session)
    try:
        await register_bot_commands(ok_bot)
    finally:
        await ok_bot.session.close()
    assert len(ok_session.set_commands) == 1
    assert [c.command for c in ok_session.set_commands[0].commands] == expected_cmds

    fail_session = FakeBotSession(fail_on_set_commands=True)
    fail_bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=fail_session)
    try:
        await register_bot_commands(fail_bot)
    finally:
        await fail_bot.session.close()


def test_patient_menu_keyboard_is_emoji_free_and_router_order_safe() -> None:
    kb = patient_menu_keyboard()
    assert isinstance(kb, ReplyKeyboardMarkup)
    assert kb.resize_keyboard is True
    assert kb.is_persistent is True
    rows = [[btn.text for btn in row] for row in kb.keyboard]
    assert rows == [
        ["План", "Опрос", "Показатели"],
        ["Прогресс", "Частые вопросы"],
        ["Написать врачу", "Настройки"],
    ]
    all_labels = [label for row in rows for label in row]
    assert set(all_labels) == MENU_BUTTON_TEXTS
    for label in all_labels:
        assert all(ch.isalpha() or ch == " " for ch in label)

    removed = remove_menu_keyboard()
    assert isinstance(removed, ReplyKeyboardRemove)
    assert removed.remove_keyboard is True

    rf_idx = ROUTER_ORDER.index("red_flag_guard")
    for post_guard in ("menu", "settings_text", "checkin", "metrics", "consultation"):
        assert rf_idx < ROUTER_ORDER.index(post_guard)

    pre_guard_names = {"start", "doctor_alerts", "reminders", "settings"}
    for router in build_default_routers():
        if router.name in pre_guard_names:
            for handler_obj in router.message.handlers:
                filter_callbacks = [f.callback for f in handler_obj.filters]
                assert any(isinstance(cb, (Command, CommandStart)) for cb in filter_callbacks), (
                    f"Pre-guard router {router.name!r} has non-command message handler"
                )
                assert all(
                    not isinstance(cb, handlers_common.PlainTextFilter) for cb in filter_callbacks
                )


async def test_plain_text_filter_excludes_menu_buttons_and_cancel() -> None:
    filt = handlers_common.NonMenuPlainTextFilter()
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    for blocked in (*MENU_BUTTON_TEXTS, CANCEL_TEXT, "отмена", "/cancel", "   "):
        msg = Message(
            message_id=1,
            date=now,
            chat=Chat(id=1, type="private"),
            text=blocked,
        )
        assert await filt(msg) is False

    allowed_msg = Message(
        message_id=2,
        date=now,
        chat=Chat(id=1, type="private"),
        text="Температура 36.6",
    )
    assert await filt(allowed_msg) is True


async def test_persistent_keyboard_attached_and_removed_across_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    clock = MutableClock(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings()

    # 1. Onboarding complete attaches persistent menu
    mem_session = _MemorySession(
        get_map={
            (db_models.DialogState, patient_id): SimpleNamespace(
                flow="consent",
                step="pending",
                data={"reminders": True, "doctor_sharing": True},
                expires_at=clock.now() + timedelta_minutes(10),
            )
        }
    )
    mem_uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(mem_session))
    monkeypatch.setattr("application.dialog.service.ob.record_consents", AsyncMock())
    consent_reply = await handle_consent_action(
        mem_uow,
        clock,
        patient_id=patient_id,
        patient_status="invited",
        action="ok",
    )
    assert consent_reply.text == t("onboarding_complete")
    assert consent_reply.reply_keyboard == "menu"

    # 2. /start and /help attach menu for active, paused, unreachable; omit for invited/unregistered
    for status in ("active", "paused", "unreachable"):
        fake_pat = SimpleNamespace(id=patient_id, pseudo_id=uuid4(), status=status)
        uow_factory = cast(
            UnitOfWorkFactory,
            _FakeUoWFactory([7101, fake_pat, None, 7102, fake_pat, None]),
        )
        dp = create_dispatcher(
            uow_factory=uow_factory,
            clock=clock,
            dispatcher=_StubTaskDispatcher(),
            storage=storage,
            settings=settings,
        )
        bot_session = FakeBotSession()
        bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=bot_session)
        try:
            for idx, cmd in enumerate(("/start", "/help"), start=7101):
                await dp.feed_update(
                    bot,
                    Update(
                        update_id=idx,
                        message=Message(
                            message_id=idx,
                            date=clock.now(),
                            chat=Chat(id=555200, type="private"),
                            from_user=User(id=555200, is_bot=False, first_name="Пациент"),
                            text=cmd,
                        ),
                    ),
                )
        finally:
            await bot.session.close()
        assert len(bot_session.sent_messages) == 2
        assert isinstance(bot_session.sent_messages[0].reply_markup, ReplyKeyboardMarkup)
        assert isinstance(bot_session.sent_messages[1].reply_markup, ReplyKeyboardMarkup)

    # /start for unregistered & /help for unregistered -> no menu
    uow_unreg = cast(UnitOfWorkFactory, _FakeUoWFactory([7110, None, None, 7111, None, None]))
    dp_unreg = create_dispatcher(
        uow_factory=uow_unreg,
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    unreg_session = FakeBotSession()
    unreg_bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=unreg_session)
    try:
        for idx, cmd in enumerate(("/start", "/help"), start=7110):
            await dp_unreg.feed_update(
                unreg_bot,
                Update(
                    update_id=idx,
                    message=Message(
                        message_id=idx,
                        date=clock.now(),
                        chat=Chat(id=555201, type="private"),
                        from_user=User(id=555201, is_bot=False, first_name="Новый"),
                        text=cmd,
                    ),
                ),
            )
    finally:
        await unreg_bot.session.close()
    assert unreg_session.sent_messages[0].reply_markup is None
    assert unreg_session.sent_messages[1].reply_markup is None

    # 3. /stop and /delete confirmation return reply_keyboard="remove" and send ReplyKeyboardRemove
    monkeypatch.setattr("application.dialog.service.ob.withdraw_consent_stop", AsyncMock())
    monkeypatch.setattr("application.dialog.service.ob.erase_patient_data_delete", AsyncMock())

    stop_mem = _MemorySession(
        get_map={
            (db_models.DialogState, patient_id): SimpleNamespace(
                flow="stop",
                step="confirm",
                data={},
                expires_at=clock.now() + timedelta_minutes(10),
            )
        }
    )
    stop_reply = await handle_consent_manage_action(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(stop_mem)),
        clock,
        patient_id=patient_id,
        action="stop_ok",
        storage=storage,
    )
    assert stop_reply.reply_keyboard == "remove"

    del_mem = _MemorySession(
        get_map={
            (db_models.DialogState, patient_id): SimpleNamespace(
                flow="delete",
                step="confirm_step2",
                data={},
                expires_at=clock.now() + timedelta_minutes(10),
            )
        }
    )
    del_reply = await handle_consent_manage_action(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(del_mem)),
        clock,
        patient_id=patient_id,
        action="del_ok",
        storage=storage,
    )
    assert del_reply.reply_keyboard == "remove"

    fake_pat_active = SimpleNamespace(id=patient_id, pseudo_id=uuid4(), status="active")
    dp_stop = create_dispatcher(
        uow_factory=cast(UnitOfWorkFactory, _FakeUoWFactory([7120, fake_pat_active, None])),
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    monkeypatch.setattr(
        settings_handler,
        "handle_consent_manage_action",
        AsyncMock(return_value=DialogReply(text=t("stop_completed"), reply_keyboard="remove")),
    )
    stop_session = FakeBotSession()
    stop_bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=stop_session)
    try:
        await dp_stop.feed_update(
            stop_bot,
            Update(
                update_id=7120,
                callback_query=CallbackQuery(
                    id="cb-7120",
                    from_user=User(id=555202, is_bot=False, first_name="Пациент"),
                    chat_instance="ci-555202",
                    data="p:stop_ok",
                    message=Message(
                        message_id=20,
                        date=clock.now(),
                        chat=Chat(id=555202, type="private"),
                        text="stop?",
                    ),
                ),
            ),
        )
    finally:
        await stop_bot.session.close()
    assert len(stop_session.sent_messages) == 1
    assert isinstance(stop_session.sent_messages[0].reply_markup, ReplyKeyboardRemove)


def timedelta_minutes(minutes: int) -> timedelta:
    return timedelta(minutes=minutes)


async def test_red_flag_guard_preempts_settings_qh_and_cancel_resets_flows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    fake_pat = SimpleNamespace(id=patient_id, pseudo_id=uuid4(), status="active")
    clock = MutableClock(datetime(2026, 12, 12, 12, 30, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings()

    # 1. Red-flag phrase while in settings_qh preempts settings_text handler
    settings_text_mock = AsyncMock()
    preempt_mock = AsyncMock(return_value=t("urgent_chest_pain"))
    monkeypatch.setattr(
        red_flag_handler,
        "check_red_flag_text",
        AsyncMock(return_value=(True, "urgent_chest_pain")),
    )
    monkeypatch.setattr(red_flag_handler, "handle_red_flag_preemption", preempt_mock)
    monkeypatch.setattr(handlers_common, "has_active_flow", AsyncMock(return_value=True))
    monkeypatch.setattr(settings_text_handler, "handle_custom_quiet_hours_text", settings_text_mock)

    dp = create_dispatcher(
        uow_factory=cast(UnitOfWorkFactory, _FakeUoWFactory([7201, fake_pat, None])),
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    try:
        await dp.feed_update(
            bot,
            Update(
                update_id=7201,
                message=Message(
                    message_id=21,
                    date=clock.now(),
                    chat=Chat(id=555203, type="private"),
                    from_user=User(id=555203, is_bot=False, first_name="Пациент"),
                    text="Боль в груди",
                ),
            ),
        )
    finally:
        await bot.session.close()
    preempt_mock.assert_awaited_once()
    settings_text_mock.assert_not_awaited()
    assert session.sent_messages[0].text == t("urgent_chest_pain")

    # 2. /cancel and "Отмена" via menu router reset dialog_state
    monkeypatch.setattr(
        red_flag_handler,
        "check_red_flag_text",
        AsyncMock(return_value=(False, None)),
    )
    clear_mock = AsyncMock()
    monkeypatch.setattr(menu_handler, "clear_dialog_state", clear_mock)
    dp_cancel = create_dispatcher(
        uow_factory=cast(
            UnitOfWorkFactory,
            _FakeUoWFactory([7202, fake_pat, None, 7203, fake_pat, None]),
        ),
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    cancel_session = FakeBotSession()
    cancel_bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=cancel_session)
    try:
        for idx, txt in enumerate(("/cancel", "Отмена"), start=7202):
            await dp_cancel.feed_update(
                cancel_bot,
                Update(
                    update_id=idx,
                    message=Message(
                        message_id=idx,
                        date=clock.now(),
                        chat=Chat(id=555204, type="private"),
                        from_user=User(id=555204, is_bot=False, first_name="Пациент"),
                        text=txt,
                    ),
                ),
            )
    finally:
        await cancel_bot.session.close()
    assert clear_mock.await_count == 2
    assert [m.text for m in cancel_session.sent_messages] == [
        t("action_cancelled"),
        t("action_cancelled"),
    ]

    # 3. Direct cancel inside checkin, metric, and settings_qh text handlers + inline p:cancel
    mem_session = _MemorySession()
    mem_uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(mem_session))
    res_chk = await handle_checkin_text(
        mem_uow, clock, patient_id=patient_id, text="Отмена", base_url="https://example.test"
    )
    res_met = await handle_metric_value_text(
        mem_uow, clock, patient_id=patient_id, text="/cancel", base_url="https://example.test"
    )
    res_qh = await handle_custom_quiet_hours_text(
        mem_uow, clock, patient_id=patient_id, text="Отмена"
    )
    res_p_cancel = await handle_consent_manage_action(
        mem_uow, clock, patient_id=patient_id, action="cancel", storage=storage
    )
    assert res_chk.text == t("action_cancelled")
    assert res_met.text == t("action_cancelled")
    assert res_qh.text == t("action_cancelled")
    assert res_p_cancel.text == t("action_cancelled")
    assert res_p_cancel.edit_message is True
    assert mem_session.committed == 4

    assert checkin_handler is not None and metrics_handler is not None


async def test_multi_checkin_selection_and_text_question_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    clock = MutableClock(datetime(2026, 12, 12, 13, 0, tzinfo=UTC))
    cdef1_id = CheckinDefId(uuid4())
    cdef2_id = CheckinDefId(uuid4())
    cdef1 = SimpleNamespace(
        id=cdef1_id,
        slug="a_morning",
        title="Утренний опрос",
        questions=[{"id": "ok_flag", "type": "bool", "text": "Всё хорошо?"}],
    )
    cdef2 = SimpleNamespace(
        id=cdef2_id,
        slug="b_symptoms",
        title="Опрос симптомов",
        questions=[{"id": "note", "type": "text", "text": "Опишите симптомы", "required": True}],
    )

    monkeypatch.setattr(
        checkin_helpers,
        "load_active_plan_version",
        AsyncMock(return_value=SimpleNamespace(id=uuid4())),
    )

    # 0 CheckinDefs -> checkin_none
    zero_session = _MemorySession(scalars_queue=[[]])
    r0 = await start_checkin_flow(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(zero_session)),
        clock,
        patient_id=patient_id,
        mode="checkin",
    )
    assert r0.text == t("checkin_none")

    # 1 CheckinDef -> starts directly at q:0 with p:cancel button
    one_session = _MemorySession(scalars_queue=[[cdef1]])
    r1 = await start_checkin_flow(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(one_session)),
        clock,
        patient_id=patient_id,
        mode="checkin",
    )
    assert "Утренний опрос" in r1.text
    assert r1.buttons[-1] == (InlineButton(t("btn_cancel"), "p:cancel"),)

    # 2 CheckinDefs -> cs:0, cs:1 + p:cancel
    two_session = _MemorySession(scalars_queue=[[cdef1, cdef2]])
    r2 = await start_checkin_flow(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(two_session)),
        clock,
        patient_id=patient_id,
        mode="checkin",
    )
    assert r2.text == t("checkin_select_prompt")
    assert r2.buttons == (
        (InlineButton("Утренний опрос", "cs:0"),),
        (InlineButton("Опрос симптомов", "cs:1"),),
        (InlineButton(t("btn_cancel"), "p:cancel"),),
    )

    # Selecting cs:1 transitions into q:0 of cdef2
    sel_session = _MemorySession(
        get_map={
            (db_models.DialogState, patient_id): SimpleNamespace(
                flow="checkin_select",
                step="select",
                data={"mode": "checkin", "checkin_ids": [str(cdef1_id), str(cdef2_id)]},
                expires_at=clock.now() + timedelta_minutes(10),
            ),
            (db_models.CheckinDef, cdef2_id): cdef2,
        }
    )
    r_sel = await select_checkin_callback(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(sel_session)),
        clock,
        patient_id=patient_id,
        checkin_idx=1,
    )
    assert "Опрос симптомов" in r_sel.text
    assert "Опишите симптомы" in r_sel.text
    assert r_sel.buttons == ((InlineButton(t("btn_cancel"), "p:cancel"),),)

    # QuestionType.TEXT validation: <= 2000 chars ok, blank / 2001 chars rejected
    text_q = QuestionSpec(id="note", type=QuestionType.TEXT, text="Опишите симптомы", required=True)
    assert checkin_helpers.parse_checkin_text_value(text_q, "  Лёгкая усталость  ") == (
        True,
        "Лёгкая усталость",
    )
    assert checkin_helpers.parse_checkin_text_value(text_q, "a" * 2000) == (True, "a" * 2000)
    assert checkin_helpers.parse_checkin_text_value(text_q, "a" * 2001) == (False, None)
    assert checkin_helpers.parse_checkin_text_value(text_q, "   ") == (False, None)

    ans_valid, req_keys, _ = validate_checkin_answers([text_q], {"note": "Слабость"})
    assert ans_valid["note"] == "Слабость"
    assert (ConditionSource.ANSWER, "note") in req_keys
    ans_blank, _, _ = validate_checkin_answers([text_q], {"note": "   "})
    assert ans_blank["note"] != ans_blank["note"]  # NaN for fail-safe


async def test_progress_summary_adherence_streak_and_recent_metrics() -> None:
    patient_id = PatientId(uuid4())
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    clock = MutableClock(now)
    pat = SimpleNamespace(id=patient_id, timezone="Asia/Yekaterinburg")  # UTC+5

    # Empty state -> progress_empty
    empty_session = _MemorySession(
        get_map={(db_models.Patient, patient_id): pat},
        scalars_queue=[[]],
        execute_queue=[[]],
    )
    assert await get_patient_progress_text(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(empty_session)),
        clock,
        patient_id=patient_id,
    ) == t("progress_empty")

    # Closed rows DESC: taken, taken, missed, taken (75% 7d/30d, streak 2)
    closed_rows = [
        SimpleNamespace(due_at=now - timedelta_minutes(60), status="taken"),
        SimpleNamespace(due_at=now - timedelta_minutes(120), status="taken"),
        SimpleNamespace(due_at=now - timedelta_minutes(180), status="missed"),
        SimpleNamespace(due_at=now - timedelta_minutes(240), status="taken"),
    ]
    metric_rows = [
        (
            SimpleNamespace(measured_at=datetime(2026, 12, 12, 6, 30, tzinfo=UTC), value=36.7),
            SimpleNamespace(title="Температура тела", unit="°C"),
        )
    ]
    pop_session = _MemorySession(
        get_map={(db_models.Patient, patient_id): pat},
        scalars_queue=[closed_rows],
        execute_queue=[metric_rows],
    )
    txt = await get_patient_progress_text(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(pop_session)),
        clock,
        patient_id=patient_id,
    )
    assert t("progress_header") in txt
    assert "75%" in txt
    assert "серия без пропусков: 2" in txt
    assert "12.12 11:30 — Температура тела: 36.7 °C" in txt


async def test_settings_quiet_hours_presets_custom_and_timezone_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    pseudo_id = uuid4()
    clock = MutableClock(datetime(2026, 12, 12, 14, 0, tzinfo=UTC))
    pat = SimpleNamespace(
        id=patient_id,
        pseudo_id=pseudo_id,
        timezone="Europe/Moscow",
        quiet_hours=None,
        show_medication_names=False,
    )

    menu_uow = cast(
        UnitOfWorkFactory,
        _MemoryUoWFactory(_MemorySession(get_map={(db_models.Patient, patient_id): pat})),
    )
    settings_reply = await get_settings_reply(menu_uow, patient_id=patient_id)
    assert any(btn.callback_data == "s:qh" for row in settings_reply.buttons for btn in row)
    assert any(btn.callback_data == "s:tz" for row in settings_reply.buttons for btn in row)

    qh_menu = get_quiet_hours_menu_reply()
    assert {btn.callback_data for row in qh_menu.buttons for btn in row} == {
        "s:q:2208",
        "s:q:2307",
        "s:q:off",
        "s:q:cust",
        "s:back",
    }
    tz_menu = get_timezone_menu_reply()
    assert any(btn.callback_data == "s:t:0" for row in tz_menu.buttons for btn in row)

    recalc_mock = AsyncMock(return_value=())
    monkeypatch.setattr(
        "application.dialog.service.recalculate_patient_occurrences_in_tx",
        recalc_mock,
    )

    preset_session = _MemorySession(scalar_queue=[pat])
    preset_uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(preset_session))
    r_preset = await apply_quiet_hours_preset(
        preset_uow, clock, patient_id=patient_id, preset="2208"
    )
    assert r_preset.text == t("settings_quiet_updated", quiet_hours="22:00-08:00")
    assert pat.quiet_hours == {"start": "22:00", "end": "08:00"}
    recalc_mock.assert_awaited_once()

    # Custom quiet hours flow: invalid start == end keeps prompt with Cancel; en-dash normalizes
    cust_start = await start_custom_quiet_hours_flow(preset_uow, clock, patient_id=patient_id)
    assert cust_start.buttons == ((InlineButton(t("btn_cancel"), "p:cancel"),),)

    r_eq = await handle_custom_quiet_hours_text(
        preset_uow, clock, patient_id=patient_id, text="22:00 \u2013 22:00"
    )
    assert r_eq.text == t("settings_quiet_invalid")
    assert r_eq.buttons == ((InlineButton(t("btn_cancel"), "p:cancel"),),)

    cust_session = _MemorySession(scalar_queue=[pat])
    r_ok = await handle_custom_quiet_hours_text(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(cust_session)),
        clock,
        patient_id=patient_id,
        text="22:30 \u2013 07:30",
    )
    assert r_ok.text == t("settings_quiet_updated", quiet_hours="22:30-07:30")
    assert pat.quiet_hours == {"start": "22:30", "end": "07:30"}

    tz_session = _MemorySession(scalar_queue=[pat])
    r_tz = await apply_timezone_selection(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(tz_session)),
        clock,
        patient_id=patient_id,
        tz_idx=0,
    )
    assert "Москва" in r_tz.text
    assert pat.timezone == "Europe/Moscow"

    r_tz_oob = await apply_timezone_selection(preset_uow, clock, patient_id=patient_id, tz_idx=99)
    assert r_tz_oob.text == t("action_cancelled")


async def test_skip_reason_idempotency_and_side_effect_followup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    pseudo_id = uuid4()
    occ_id = OccurrenceId(uuid4())
    clock = MutableClock(datetime(2026, 12, 12, 15, 0, tzinfo=UTC))

    # 1. handle_reminder_callback_reply offers 4 sr: buttons when skipped and changed=True
    monkeypatch.setattr(
        "application.dialog.service.record_patient_action",
        AsyncMock(
            return_value=RecordActionResult(
                occurrence_id=occ_id,
                changed=True,
                status="skipped",
                message_key="reminder_marked_skipped",
            )
        ),
    )
    mem_uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    rem_reply = await handle_reminder_callback_reply(
        mem_uow,
        clock,
        patient_id=patient_id,
        occurrence_id=occ_id,
        action="skipped",
        base_url="https://example.test",
    )
    assert t("skip_reason_prompt") in rem_reply.text
    cb_list = [btn.callback_data for row in rem_reply.buttons for btn in row]
    assert cb_list == [
        f"sr:{occ_id.hex}:f",
        f"sr:{occ_id.hex}:t",
        f"sr:{occ_id.hex}:s",
        f"sr:{occ_id.hex}:m",
    ]

    # When already closed (changed=False), no skip-reason prompt
    monkeypatch.setattr(
        "application.dialog.service.record_patient_action",
        AsyncMock(
            return_value=RecordActionResult(
                occurrence_id=occ_id,
                changed=False,
                status="skipped",
                message_key="reminder_already_closed",
            )
        ),
    )
    replay_rem = await handle_reminder_callback_reply(
        mem_uow,
        clock,
        patient_id=patient_id,
        occurrence_id=occ_id,
        action="skipped",
        base_url="https://example.test",
    )
    assert replay_rem.text == t("reminder_already_closed")
    assert replay_rem.buttons == ()

    # 2. handle_skip_reason_callback validates ownership & status, and is idempotent
    foreign_occ = SimpleNamespace(id=occ_id, patient_id=uuid4(), status="skipped")
    pat = SimpleNamespace(id=patient_id, pseudo_id=pseudo_id)
    foreign_sess = _MemorySession(
        get_map={
            (db_models.ReminderOccurrence, occ_id): foreign_occ,
            (db_models.Patient, patient_id): pat,
        }
    )
    r_foreign = await handle_skip_reason_callback(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(foreign_sess)),
        clock,
        patient_id=patient_id,
        occurrence_id=occ_id,
        reason="forgot",
    )
    assert r_foreign.text == t("error_unauthorized_callback")

    # First click on side_effect records event_log and offers sf: buttons
    own_occ = SimpleNamespace(id=occ_id, patient_id=patient_id, status="skipped")
    first_sess = _MemorySession(
        get_map={
            (db_models.ReminderOccurrence, occ_id): own_occ,
            (db_models.Patient, patient_id): pat,
        },
        scalars_queue=[[]],
    )
    r_se = await handle_skip_reason_callback(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(first_sess)),
        clock,
        patient_id=patient_id,
        occurrence_id=occ_id,
        reason="side_effect",
    )
    assert len(first_sess.added) == 1
    assert r_se.text == t("skip_reason_side_effect_followup")
    assert [btn.callback_data for row in r_se.buttons for btn in row] == [
        f"sf:{occ_id.hex}:c",
        f"sf:{occ_id.hex}:a",
    ]

    # Duplicate click on same occurrence_id does NOT append second EventLog
    dup_payload = {"occurrence_id": str(occ_id), "reason": "side_effect"}
    dup_sess = _MemorySession(
        get_map={
            (db_models.ReminderOccurrence, occ_id): own_occ,
            (db_models.Patient, patient_id): pat,
        },
        scalars_queue=[[SimpleNamespace(payload=dup_payload)]],
    )
    r_dup = await handle_skip_reason_callback(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(dup_sess)),
        clock,
        patient_id=patient_id,
        occurrence_id=occ_id,
        reason="forgot",
    )
    assert len(dup_sess.added) == 0
    assert r_dup.text == t("skip_reason_saved", reason_label=t("btn_skip_forgot"))

    # 3. handle_skip_followup_callback routes to checkin or ask
    monkeypatch.setattr(
        dialog_flows, "start_checkin_flow", AsyncMock(return_value=DialogReply("chk"))
    )
    monkeypatch.setattr(dialog_flows, "start_ask_flow", AsyncMock(return_value=DialogReply("ask")))
    fu_sess = _MemorySession(get_map={(db_models.ReminderOccurrence, occ_id): own_occ})
    fu_uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(fu_sess))
    assert (
        await handle_skip_followup_callback(
            fu_uow, clock, patient_id=patient_id, occurrence_id=occ_id, action="checkin"
        )
    ).text == "chk"
    assert (
        await handle_skip_followup_callback(
            fu_uow, clock, patient_id=patient_id, occurrence_id=occ_id, action="ask"
        )
    ).text == "ask"


async def test_resolve_doctor_binder_builds_default_redis_binder_and_closes() -> None:
    uow_factory = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    clock = MutableClock(datetime(2026, 12, 15, 12, 0, tzinfo=UTC))
    settings = Settings(redis_url="redis://localhost:6379/0")

    binder, owned_store = _resolve_doctor_binder(
        uow_factory=uow_factory,
        clock=clock,
        settings=settings,
        doctor_binder=None,
    )
    try:
        assert isinstance(binder, DoctorTelegramBinder)
        assert isinstance(owned_store, RedisAuthStore)
    finally:
        if owned_store is not None:
            await owned_store.aclose()


def test_resolve_doctor_binder_preserves_injected_binder() -> None:
    class _FakeBinder:
        async def bind_doctor_telegram(
            self, *, raw_token: str, telegram_chat_id: int
        ) -> DoctorBindResult:
            return DoctorBindResult(bound=True)

    uow_factory = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    clock = MutableClock(datetime(2026, 12, 15, 12, 0, tzinfo=UTC))
    fake_binder = _FakeBinder()

    binder, owned_store = _resolve_doctor_binder(
        uow_factory=uow_factory,
        clock=clock,
        settings=Settings(redis_url=" "),
        doctor_binder=fake_binder,
    )
    assert binder is fake_binder
    assert owned_store is None


def test_resolve_doctor_binder_rejects_empty_redis_url() -> None:
    uow_factory = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    clock = MutableClock(datetime(2026, 12, 15, 12, 0, tzinfo=UTC))

    with pytest.raises(ValueError, match="REDIS_URL must not be empty"):
        _resolve_doctor_binder(
            uow_factory=uow_factory,
            clock=clock,
            settings=Settings(redis_url=" "),
            doctor_binder=None,
        )


async def test_doctor_alerts_use_localized_reasons_and_query_consultation_url() -> None:

    now = datetime(2026, 12, 15, 12, 30, tzinfo=UTC)
    clock = MutableClock(now)
    doctor_id = uuid4()
    patient_id = PatientId(uuid4())
    pseudo_id = uuid4()
    doctor = SimpleNamespace(id=doctor_id, is_active=True, telegram_chat_id=999001)
    patient = SimpleNamespace(
        id=patient_id,
        doctor_id=doctor_id,
        pseudo_id=pseudo_id,
        status="active",
        deleted_at=None,
    )

    class _OutboxCapturingSession(_MemorySession):
        def __init__(
            self,
            *,
            get_map: dict[tuple[type[object], object], object],
            scalar_queue: list[object],
        ) -> None:
            super().__init__(get_map=get_map, scalar_queue=scalar_queue)
            self.outbox_payloads: list[dict[str, object]] = []

        async def scalar(self, stmt: object) -> object:
            compile_fn = getattr(stmt, "compile", None)
            if callable(compile_fn):
                params = getattr(compile_fn(), "params", None)
                if isinstance(params, dict) and isinstance(params.get("payload"), dict):
                    self.outbox_payloads.append(params["payload"])
            return await super().scalar(stmt)

    class _FlushableUoW(_MemoryUoW):
        async def flush(self) -> None:
            await self.session.flush()

    class _FlushableUoWFactory:
        def __init__(self, session: _MemorySession) -> None:
            self._session = session

        def __call__(self) -> _FlushableUoW:
            return _FlushableUoW(self._session)

    esc_outbox_id = uuid4()
    esc_session = _OutboxCapturingSession(
        get_map={(db_models.Doctor, doctor_id): doctor},
        scalar_queue=[esc_outbox_id],
    )
    esc_res = await create_escalation_in_tx(
        cast(AsyncSession, esc_session),
        patient=cast(db_models.Patient, patient),
        reason=EscalationReason.MISS_STREAK,
        level=TriageLevel.CONTACT_DOCTOR,
        context={},
        dedup_key=None,
        now=now,
        base_url="https://cabinet.example.test",
    )
    assert esc_res.outbox_id == OutboxId(esc_outbox_id)
    assert len(esc_session.outbox_payloads) == 1
    esc_text = str(esc_session.outbox_payloads[0]["text"])
    assert t("alert_reason_miss_streak") in esc_text
    assert "miss_streak" not in esc_text
    assert f"https://cabinet.example.test/patients/{patient_id}" in esc_text

    cons_outbox_id = uuid4()
    cons_session = _OutboxCapturingSession(
        get_map={(db_models.Doctor, doctor_id): doctor},
        scalar_queue=[patient, cons_outbox_id],
    )
    cons_res = await open_consultation(
        cast(UnitOfWorkFactory, _FlushableUoWFactory(cons_session)),
        clock,
        patient_id=patient_id,
        source="button",
        initial_text="Нужен совет по уходу",
        base_url="https://cabinet.example.test",
    )
    assert cons_res.outbox_ids == (OutboxId(cons_outbox_id),)
    assert len(cons_session.outbox_payloads) == 1
    cons_text = str(cons_session.outbox_payloads[0]["text"])
    assert t("alert_consultation_button") in cons_text
    assert "consultation:" not in cons_text
    assert (
        f"https://cabinet.example.test/consultations?consultation_id={cons_res.consultation_id}"
        in cons_text
    )
    open_events = [item for item in cons_session.added if isinstance(item, db_models.EventLog)]
    assert len(open_events) == 1
    assert open_events[0].type == "consultation_opened"
    assert open_events[0].actor_type == "patient"
    assert open_events[0].actor_id is None
    assert open_events[0].patient_pseudo_id == pseudo_id

    cons_row = SimpleNamespace(
        id=cons_res.consultation_id,
        patient_id=patient_id,
        doctor_id=doctor_id,
        status="queued",
    )
    msg_session = _MemorySession(
        get_map={(db_models.Patient, patient_id): patient},
        scalar_queue=[cons_row],
    )
    await add_patient_message(
        cast(UnitOfWorkFactory, _FlushableUoWFactory(msg_session)),
        clock,
        patient_id=patient_id,
        consultation_id=cons_res.consultation_id,
        body="Дополнительный вопрос",
    )
    msg_events = [item for item in msg_session.added if isinstance(item, db_models.EventLog)]
    assert len(msg_events) == 1
    assert msg_events[0].type == "consultation_patient_message"
    assert msg_events[0].actor_type == "patient"
    assert msg_events[0].actor_id is None
    assert msg_events[0].patient_pseudo_id == pseudo_id


def test_worker_maintenance_reexports_thin_ast_and_no_sql_imports() -> None:
    assert worker_maintenance.SweepSummary is AppSweepSummary
    assert worker_maintenance.CleanupSummary is AppCleanupSummary
    assert worker_maintenance.LLM_SWEEP_GRACE_SECONDS == APP_LLM_SWEEP_GRACE_SECONDS
    assert worker_maintenance.sweep_pending_work_once is app_sweep_pending_work_once
    assert worker_maintenance.run_cleanup_and_retention is app_run_cleanup_and_retention

    assert worker_tasks.SweepSummary is AppSweepSummary
    assert worker_tasks.CleanupSummary is AppCleanupSummary
    assert worker_tasks.sweep_pending_work_once is app_sweep_pending_work_once
    assert worker_tasks.run_cleanup_and_retention is app_run_cleanup_and_retention

    positional = worker_maintenance.SweepSummary(1, 2, 3, 4)
    assert positional.pending_llm_artifacts == 0

    worker_dir = PROJECT_ROOT / "src" / "worker"
    checked_modules = ("tasks.py", "_maintenance.py", "llm_tasks.py", "scheduler.py")
    violations: list[str] = []
    for fname in checked_modules:
        path = worker_dir / fname
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=fname)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno is not None
                line_count = node.end_lineno - node.lineno + 1
                if line_count > MAX_HANDLER_FUNCTION_LINES:
                    violations.append(
                        f"{fname}:{node.lineno} {node.name} has {line_count} lines "
                        f"(max {MAX_HANDLER_FUNCTION_LINES})"
                    )
    assert violations == [], "\n".join(violations)

    sql_violations: list[str] = []
    for fname in ("_maintenance.py", "tasks.py"):
        rel = f"src/worker/{fname}"
        source = (worker_dir / fname).read_text(encoding="utf-8")
        for lineno, mod in _collect_imports(source, rel):
            top = mod.split(".", 1)[0]
            if (
                top == "sqlalchemy"
                or mod == "infrastructure.db"
                or mod.startswith("infrastructure.db.")
            ):
                sql_violations.append(f"{rel}:{lineno}: forbidden import '{mod}'")
    assert sql_violations == [], "\n".join(sql_violations)


async def test_export_anonymized_csv_audits_both_doctor_api_and_admin_cli() -> None:
    now = datetime(2026, 12, 15, 13, 0, tzinfo=UTC)
    clock = MutableClock(now)
    doc_id = DoctorId(uuid4())

    doc_session = _MemorySession(execute_queue=[[]])
    csv_doc = await export_anonymized_csv(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(doc_session)),
        clock,
        doctor_id=doc_id,
        days=30,
    )
    assert "patient_pseudo_id" in csv_doc
    assert doc_session.committed == 1
    assert len(doc_session.added) == 1
    doc_audit = doc_session.added[0]
    assert isinstance(doc_audit, db_models.DoctorAudit)
    assert doc_audit.doctor_id == doc_id
    assert doc_audit.actor_kind == "doctor"
    assert doc_audit.action == "export_csv"
    assert doc_audit.entity == "metrics"
    assert doc_audit.entity_id is None

    cli_session = _MemorySession(execute_queue=[[]])
    csv_cli = await export_anonymized_csv(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(cli_session)),
        clock,
        doctor_id=None,
        days=30,
    )
    assert "patient_pseudo_id" in csv_cli
    assert cli_session.committed == 1
    assert len(cli_session.added) == 1
    cli_audit = cli_session.added[0]
    assert isinstance(cli_audit, db_models.DoctorAudit)
    assert cli_audit.doctor_id is None
    assert cli_audit.actor_kind == "admin_cli"
    assert cli_audit.action == "export_csv"
    assert cli_audit.entity == "metrics"
    assert cli_audit.entity_id is None


async def test_callback_ack_middleware_answers_once_before_handler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    fake_pat = SimpleNamespace(id=patient_id, pseudo_id=uuid4(), status="active")
    uow_factory = cast(UnitOfWorkFactory, _FakeUoWFactory([7301, fake_pat, None]))
    clock = MutableClock(datetime(2026, 12, 15, 13, 10, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings()
    bot_session = FakeBotSession()
    observed_acks_inside_handler: list[int] = []

    async def _recording_manage(*args: object, **kwargs: object) -> DialogReply:
        del args, kwargs
        observed_acks_inside_handler.append(len(bot_session.answered_callbacks))
        return DialogReply(text=t("stop_completed"), reply_keyboard="remove")

    monkeypatch.setattr(settings_handler, "handle_consent_manage_action", _recording_manage)

    dp = create_dispatcher(
        uow_factory=uow_factory,
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=bot_session)
    try:
        await dp.feed_update(
            bot,
            Update(
                update_id=7301,
                callback_query=CallbackQuery(
                    id="cb-early-7301",
                    from_user=User(id=555301, is_bot=False, first_name="Пациент"),
                    chat_instance="ci-555301",
                    data="p:stop_ok",
                    message=Message(
                        message_id=30,
                        date=clock.now(),
                        chat=Chat(id=555301, type="private"),
                        text="stop?",
                    ),
                ),
            ),
        )
    finally:
        await bot.session.close()

    assert observed_acks_inside_handler == [1]
    assert len(bot_session.answered_callbacks) == 1
    assert bot_session.answered_callbacks[0].callback_query_id == "cb-early-7301"


async def test_callback_ack_middleware_warns_and_runs_handler_on_bad_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    warnings: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        bot_middlewares.logger,
        "warning",
        lambda event, **kw: warnings.append((event, kw)),
    )

    class _ExpiredCallbackSession(FakeBotSession):
        async def make_request(
            self,
            bot: Bot,
            method: TelegramMethod[_TelegramT],
            *args: object,
            **kwargs: object,
        ) -> _TelegramT:
            if isinstance(method, AnswerCallbackQuery):
                raise TelegramBadRequest(method=method, message="Bad Request: query is too old")
            return await super().make_request(bot, method, *args, **kwargs)

    bot = Bot(
        token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        session=_ExpiredCallbackSession(),
    )
    mw = bot_middlewares.CallbackAckMiddleware()
    handler_calls: list[str] = []

    async def _handler(event: object, data: dict[str, object]) -> str:
        del event, data
        handler_calls.append("called")
        return "ok"

    cb = CallbackQuery(
        id="cb-expired",
        from_user=User(id=555302, is_bot=False, first_name="Пациент"),
        chat_instance="ci-555302",
        data="p:stop_ok",
    ).as_(bot)
    try:
        res = await mw(_handler, cb, {"bot": bot})
    finally:
        await bot.session.close()

    assert res == "ok"
    assert handler_calls == ["called"]
    assert warnings == [
        ("telegram_callback_ack_failed", {"error_type": "TelegramBadRequest"}),
    ]


@pytest.mark.parametrize(
    ("item_kind", "expected_button_key", "expected_confirm_key"),
    [
        ("medication", "btn_taken", "reminder_marked_taken"),
        ("measurement", "btn_done", "reminder_marked_done"),
        ("procedure", "btn_done", "reminder_marked_done"),
    ],
)
async def test_reminder_button_and_confirmation_depend_on_item_kind(
    item_kind: str,
    expected_button_key: str,
    expected_confirm_key: str,
) -> None:
    occ_id = OccurrenceId(uuid4())
    patient_id = PatientId(uuid4())
    item_id = uuid4()
    clock = MutableClock(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))
    patient = SimpleNamespace(
        id=patient_id,
        pseudo_id=uuid4(),
        status="active",
        timezone="Europe/Moscow",
        show_medication_names=False,
    )
    item = SimpleNamespace(
        id=item_id,
        kind=item_kind,
        title="Пункт плана",
        instructions="Инструкция",
        remind_policy={},
        escalation_policy={},
    )

    msg = build_reminder_message(
        occurrence_id=occ_id,
        due_at=datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
        attempt=1,
        patient=cast(db_models.Patient, patient),
        item=cast(db_models.PlanItem, item),
    )
    assert msg.buttons[0][0].text == t(expected_button_key)

    repeat_msg = build_reminder_message(
        occurrence_id=occ_id,
        due_at=datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
        attempt=2,
        patient=cast(db_models.Patient, patient),
        item=cast(db_models.PlanItem, item),
    )
    assert "действие по плану" in repeat_msg.text

    occ = SimpleNamespace(
        id=occ_id,
        patient_id=patient_id,
        plan_item_id=item_id,
        status="sent",
        closed_at=None,
        snooze_count=0,
        next_send_at=clock.now(),
        window_end=datetime(2026, 12, 12, 15, 0, tzinfo=UTC),
    )
    mem_session = _MemorySession(
        get_map={
            (db_models.Patient, patient_id): patient,
            (db_models.PlanItem, item_id): item,
        },
        scalar_queue=[occ, uuid4()],
    )
    res = await record_patient_action(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(mem_session)),
        clock,
        patient_id=patient_id,
        occurrence_id=occ_id,
        action="taken",
    )
    assert res.changed is True
    assert res.message_key == expected_confirm_key


def test_get_pause_prompt_paused_returns_resume_prompt_and_button() -> None:
    paused_reply = get_pause_prompt("paused")
    assert "приостановить" not in paused_reply.text.lower()
    assert "возобновить" in paused_reply.text.lower()
    assert paused_reply.buttons == (
        (
            InlineButton(t("btn_confirm_resume"), "p:resume"),
            InlineButton(t("btn_cancel"), "p:cancel"),
        ),
    )

    active_reply = get_pause_prompt("active")
    assert active_reply.text == t("pause_prompt")
    assert active_reply.buttons == (
        (
            InlineButton(t("btn_confirm_pause"), "p:pause"),
            InlineButton(t("btn_cancel"), "p:cancel"),
        ),
    )


def test_render_question_reply_wide_scale_uses_text_fallback() -> None:
    wide_scale_q = QuestionSpec(
        id="pain_vas",
        type=QuestionType.SCALE,
        text="Оцените уровень боли по шкале от 0 до 100",
        min=0,
        max=100,
        required=True,
    )
    reply = checkin_helpers.render_question_reply(None, 0, wide_scale_q)
    assert all(not btn.callback_data.startswith("q:") for row in reply.buttons for btn in row)
    assert reply.buttons == ((InlineButton(t("btn_cancel"), "p:cancel"),),)
    assert checkin_helpers.parse_checkin_text_value(wide_scale_q, "55") == (True, 55)


async def test_msg_photo_rejects_oversized_before_download_and_handles_download_error(
    tmp_path: Path,
) -> None:
    patient_id = PatientId(uuid4())
    actor = bot_middlewares.ActorContext(
        telegram_user_id=555401,
        patient_id=patient_id,
        patient_pseudo_id=uuid4(),
        patient_status="active",
        doctor_id=None,
    )
    uow_factory = cast(UnitOfWorkFactory, _FakeUoWFactory([]))
    clock = MutableClock(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings(app_env="test", app_base_url="https://cabinet.example.test")
    dispatcher = _StubTaskDispatcher()

    session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    try:
        oversized_msg = Message(
            message_id=101,
            date=datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
            chat=Chat(id=555401, type="private"),
            from_user=User(id=555401, is_bot=False, first_name="Пациент"),
            photo=[
                PhotoSize(
                    file_id="big-photo-1",
                    file_unique_id="big-photo-uniq-1",
                    width=4000,
                    height=3000,
                    file_size=6_000_000,
                )
            ],
        ).as_(bot)
        oversized_downloader = AsyncMock(return_value=b"unused")
        await consultation_handler.msg_photo(
            oversized_msg,
            actor,
            uow_factory,
            clock,
            storage,
            dispatcher,
            settings,
            photo_downloader=oversized_downloader,
        )
        oversized_downloader.assert_not_awaited()
        assert session.sent_messages[-1].text == t("consultation_attachment_invalid")

        valid_msg = Message(
            message_id=102,
            date=datetime(2026, 12, 12, 12, 1, tzinfo=UTC),
            chat=Chat(id=555401, type="private"),
            from_user=User(id=555401, is_bot=False, first_name="Пациент"),
            photo=[
                PhotoSize(
                    file_id="ok-photo-1",
                    file_unique_id="ok-photo-uniq-1",
                    width=800,
                    height=600,
                    file_size=120_000,
                )
            ],
        ).as_(bot)
        failing_downloader = AsyncMock(side_effect=RuntimeError("telegram download failed"))
        await consultation_handler.msg_photo(
            valid_msg,
            actor,
            uow_factory,
            clock,
            storage,
            dispatcher,
            settings,
            photo_downloader=failing_downloader,
        )
        failing_downloader.assert_awaited_once()
        assert session.sent_messages[-1].text == t("error_generic")
    finally:
        await bot.session.close()


async def test_navigation_commands_and_settings_nav_clear_dialog_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    clock = MutableClock(datetime(2026, 12, 16, 10, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings()

    cleared_calls: list[PatientId] = []

    async def _track_clear(_uow: UnitOfWorkFactory, *, patient_id: PatientId) -> None:
        cleared_calls.append(patient_id)

    monkeypatch.setattr(start_handler, "clear_dialog_state", _track_clear)
    monkeypatch.setattr(reminders_handler, "clear_dialog_state", _track_clear)
    monkeypatch.setattr(menu_handler, "clear_dialog_state", _track_clear)
    monkeypatch.setattr(settings_handler, "clear_dialog_state", _track_clear)
    monkeypatch.setattr(metrics_handler, "clear_dialog_state", _track_clear)
    monkeypatch.setattr(consultation_handler, "clear_dialog_state", _track_clear)
    monkeypatch.setattr(
        reminders_handler, "get_patient_plan_text", AsyncMock(return_value="plan-ok")
    )
    monkeypatch.setattr(
        menu_handler, "get_patient_progress_text", AsyncMock(return_value="progress-ok")
    )
    monkeypatch.setattr(
        settings_handler,
        "get_settings_reply",
        AsyncMock(return_value=DialogReply(text="settings-ok", edit_message=True)),
    )
    monkeypatch.setattr(
        consultation_handler,
        "get_faq_menu",
        AsyncMock(return_value=DialogReply(text="faq-ok")),
    )
    monkeypatch.setattr(
        metrics_handler,
        "start_metrics_flow",
        AsyncMock(return_value=DialogReply(text="metrics-ok")),
    )
    upsert_mock = AsyncMock()
    monkeypatch.setattr(settings_handler, "upsert_dialog_state", upsert_mock)

    commands = (
        "/start",
        "/plan",
        "/progress",
        "/settings",
        "/faq",
        "/metrics",
        "/help",
        "/pause",
        "/stop",
        "/delete",
    )
    fake_pat = SimpleNamespace(id=patient_id, pseudo_id=uuid4(), status="active")
    scalars: list[object] = []
    for idx in range(len(commands)):
        scalars.extend([8100 + idx, fake_pat, None])
    # Plus 3 settings nav callbacks: s:qh, s:tz, s:back
    for idx in range(3):
        scalars.extend([8200 + idx, fake_pat, None])
    # Plus paused /start
    paused_pat = SimpleNamespace(id=patient_id, pseudo_id=uuid4(), status="paused")
    scalars.extend([8300, paused_pat, None])

    dp = create_dispatcher(
        uow_factory=cast(UnitOfWorkFactory, _FakeUoWFactory(scalars)),
        clock=clock,
        dispatcher=_StubTaskDispatcher(),
        storage=storage,
        settings=settings,
    )
    session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    try:
        for idx, cmd in enumerate(commands):
            await dp.feed_update(
                bot,
                Update(
                    update_id=8100 + idx,
                    message=Message(
                        message_id=idx + 1,
                        date=clock.now(),
                        chat=Chat(id=555501, type="private"),
                        from_user=User(id=555501, is_bot=False, first_name="Пациент"),
                        text=cmd,
                    ),
                ),
            )
        for idx, cb_data in enumerate(("s:qh", "s:tz", "s:back")):
            await dp.feed_update(
                bot,
                Update(
                    update_id=8200 + idx,
                    callback_query=CallbackQuery(
                        id=f"cb-nav-{idx}",
                        from_user=User(id=555501, is_bot=False, first_name="Пациент"),
                        chat_instance="ci-555501",
                        data=cb_data,
                        message=Message(
                            message_id=50 + idx,
                            date=clock.now(),
                            chat=Chat(id=555501, type="private"),
                            text="settings",
                        ),
                    ),
                ),
            )
        await dp.feed_update(
            bot,
            Update(
                update_id=8300,
                message=Message(
                    message_id=99,
                    date=clock.now(),
                    chat=Chat(id=555501, type="private"),
                    from_user=User(id=555501, is_bot=False, first_name="Пациент"),
                    text="/start",
                ),
            ),
        )
    finally:
        await bot.session.close()

    assert len(cleared_calls) == len(commands) + 3 + 1
    assert all(pid == patient_id for pid in cleared_calls)
    upsert_mock.assert_awaited_once()
    assert upsert_mock.call_args.kwargs["flow"] == "stop"
    assert upsert_mock.call_args.kwargs["step"] == "confirm"

    # s:t: (apply_timezone_selection) also clears dialog_state
    monkeypatch.setattr(
        "application.dialog.service.recalculate_patient_occurrences_in_tx",
        AsyncMock(return_value=()),
    )
    tz_pat = SimpleNamespace(
        id=patient_id,
        pseudo_id=uuid4(),
        timezone="UTC",
        quiet_hours=None,
        show_medication_names=False,
    )
    tz_sess = _MemorySession(scalar_queue=[tz_pat])
    tz_reply = await apply_timezone_selection(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(tz_sess)),
        clock,
        patient_id=patient_id,
        tz_idx=0,
    )
    assert "Москва" in tz_reply.text
    assert len(tz_sess.executed) == 1  # DELETE dialog_states


async def test_checkin_callback_edits_previous_question_and_handles_stale_question() -> None:
    patient_id = PatientId(uuid4())
    clock = MutableClock(datetime(2026, 12, 16, 11, 0, tzinfo=UTC))
    cdef_id = CheckinDefId(uuid4())
    cdef = SimpleNamespace(
        id=cdef_id,
        slug="daily",
        title="Ежедневный опрос",
        questions=[
            {"id": "q0", "type": "bool", "text": "Вопрос 1?"},
            {"id": "q1", "type": "bool", "text": "Вопрос 2?"},
        ],
    )

    # Answering q:0 transitions to q:1 with edit_message=True (replaces old keyboard)
    sess_q0 = _MemorySession(
        get_map={
            (db_models.DialogState, patient_id): SimpleNamespace(
                flow="checkin",
                step="q:0",
                data={"checkin_def_id": str(cdef_id), "q_idx": 0, "answers": {}},
                expires_at=clock.now() + timedelta_minutes(10),
            ),
            (db_models.CheckinDef, cdef_id): cdef,
        }
    )
    next_reply = await handle_checkin_callback(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(sess_q0)),
        clock,
        patient_id=patient_id,
        question_idx=0,
        option_idx=0,
        base_url="https://example.test",
    )
    assert next_reply.text == "Вопрос 2?"
    assert next_reply.edit_message is True
    assert next_reply.buttons[0][0].callback_data == "q:1:0"

    # Clicking stale q:0 while active question is q:1 gives clear message without cancelling
    sess_stale = _MemorySession(
        get_map={
            (db_models.DialogState, patient_id): SimpleNamespace(
                flow="checkin",
                step="q:1",
                data={"checkin_def_id": str(cdef_id), "q_idx": 1, "answers": {"q0": True}},
                expires_at=clock.now() + timedelta_minutes(10),
            ),
            (db_models.CheckinDef, cdef_id): cdef,
        }
    )
    stale_reply = await handle_checkin_callback(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(sess_stale)),
        clock,
        patient_id=patient_id,
        question_idx=0,
        option_idx=1,
        base_url="https://example.test",
    )
    assert stale_reply.text == "Этот вопрос уже отвечен, выберите ответ на текущий вопрос ниже."
    assert sess_stale.executed == []


async def test_photo_blocked_before_download_for_any_non_consultation_flow(
    tmp_path: Path,
) -> None:
    patient_id = PatientId(uuid4())
    actor = bot_middlewares.ActorContext(
        telegram_user_id=555502,
        patient_id=patient_id,
        patient_pseudo_id=PatientPseudoId(uuid4()),
        patient_status="active",
        doctor_id=None,
    )
    clock = MutableClock(datetime(2026, 12, 16, 11, 30, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)
    settings = Settings(app_env="test", app_base_url="https://cabinet.example.test")
    dispatcher = _StubTaskDispatcher()
    session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    try:
        photo_msg = Message(
            message_id=201,
            date=clock.now(),
            chat=Chat(id=555502, type="private"),
            from_user=User(id=555502, is_bot=False, first_name="Пациент"),
            photo=[
                PhotoSize(
                    file_id="flow-photo-1",
                    file_unique_id="flow-photo-uniq-1",
                    width=800,
                    height=600,
                    file_size=120_000,
                )
            ],
        ).as_(bot)

        for blocked_flow in (
            "checkin",
            "visit",
            "checkin_select",
            "metric",
            "settings_qh",
            "delete",
            "stop",
            "consultation_confirm",
        ):
            mem = _MemorySession(
                get_map={
                    (db_models.DialogState, patient_id): SimpleNamespace(
                        flow=blocked_flow,
                        step="step",
                        data={},
                        expires_at=clock.now() + timedelta_minutes(10),
                    )
                }
            )
            uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(mem))
            downloader = AsyncMock(return_value=b"unused")
            await consultation_handler.msg_photo(
                photo_msg,
                actor,
                uow,
                clock,
                storage,
                dispatcher,
                settings,
                photo_downloader=downloader,
            )
            downloader.assert_not_awaited()
            assert session.sent_messages[-1].text == consultation_handler.PHOTO_BLOCKED_TEXT

            direct = await handle_consultation_photo(
                uow,
                clock,
                patient_id=patient_id,
                data=b"\xff\xd8\xff\xe0",
                caption=None,
                storage=storage,
                base_url=settings.app_base_url,
                dispatcher=dispatcher,
            )
            assert direct.text == consultation_handler.PHOTO_BLOCKED_TEXT

        # Active consultation flow allows photo download
        cons_mem = _MemorySession(
            get_map={
                (db_models.DialogState, patient_id): SimpleNamespace(
                    flow="consultation",
                    step="await_message",
                    data={},
                    expires_at=clock.now() + timedelta_minutes(10),
                )
            }
        )
        cons_downloader = AsyncMock(return_value=b"not-an-image")
        await consultation_handler.msg_photo(
            photo_msg,
            actor,
            cast(UnitOfWorkFactory, _MemoryUoWFactory(cons_mem)),
            clock,
            storage,
            dispatcher,
            settings,
            photo_downloader=cons_downloader,
        )
        cons_downloader.assert_awaited_once()
        assert session.sent_messages[-1].text == t("consultation_attachment_invalid")
    finally:
        await bot.session.close()


async def test_cancel_callbacks_edit_message_and_stop_ok_requires_active_dialog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    clock = MutableClock(datetime(2026, 12, 16, 12, 0, tzinfo=UTC))
    storage = AttachmentStorage(tmp_path)

    withdraw_mock = AsyncMock()
    monkeypatch.setattr("application.dialog.service.ob.withdraw_consent_stop", withdraw_mock)

    # p:cancel and k:cancel return edit_message=True
    mem_cancel = _MemorySession()
    uow_cancel = cast(UnitOfWorkFactory, _MemoryUoWFactory(mem_cancel))
    p_cancel = await handle_consent_manage_action(
        uow_cancel, clock, patient_id=patient_id, action="cancel", storage=storage
    )
    k_cancel = await handle_consultation_confirm(
        uow_cancel, clock, patient_id=patient_id, action="cancel", base_url="https://example.test"
    )
    assert p_cancel.text == t("action_cancelled") and p_cancel.edit_message is True
    assert k_cancel.text == t("action_cancelled") and k_cancel.edit_message is True

    # p:stop_ok without active stop:confirm dialog_state is rejected and edits message
    empty_uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    stale_stop = await handle_consent_manage_action(
        empty_uow, clock, patient_id=patient_id, action="stop_ok", storage=storage
    )
    assert stale_stop.text == t("action_cancelled")
    assert stale_stop.edit_message is True
    withdraw_mock.assert_not_awaited()

    # p:stop_ok with active stop:confirm succeeds
    valid_mem = _MemorySession(
        get_map={
            (db_models.DialogState, patient_id): SimpleNamespace(
                flow="stop",
                step="confirm",
                data={},
                expires_at=clock.now() + timedelta_minutes(10),
            )
        }
    )
    ok_stop = await handle_consent_manage_action(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(valid_mem)),
        clock,
        patient_id=patient_id,
        action="stop_ok",
        storage=storage,
    )
    assert ok_stop.text == t("stop_completed")
    assert ok_stop.reply_keyboard == "remove"
    withdraw_mock.assert_awaited_once()


async def test_metric_formatting_strips_dot_zero_and_pluralizes_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    now = datetime(2026, 12, 16, 12, 30, tzinfo=UTC)
    clock = MutableClock(now)

    # 1. select_metric_callback strips .0 from min/max bounds
    pain_def = checkin_helpers.MetricDefSnapshot(
        key="pain", title="Уровень боли", unit="баллы", min_value=0.0, max_value=10.0
    )
    monkeypatch.setattr(checkin_helpers, "load_metric_defs", AsyncMock(return_value=[pain_def]))
    sel_uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    prompt_reply = await select_metric_callback(sel_uow, clock, patient_id=patient_id, metric_idx=0)
    assert "от 0 до 10:" in prompt_reply.text
    assert ".0" not in prompt_reply.text

    # 2. Invalid metric value formats bounds without .0 and pluralizes unit
    metric_state = SimpleNamespace(
        flow="metric",
        step="await_value",
        data={
            "metric_key": "pain",
            "title": "Уровень боли",
            "unit": "баллы",
            "min_value": 0.0,
            "max_value": 10.0,
        },
        expires_at=now + timedelta_minutes(10),
    )
    inv_uow = cast(
        UnitOfWorkFactory,
        _MemoryUoWFactory(
            _MemorySession(get_map={(db_models.DialogState, patient_id): metric_state})
        ),
    )
    inv_reply = await handle_metric_value_text(
        inv_uow, clock, patient_id=patient_id, text="abc", base_url="https://example.test"
    )
    assert "(0–10 баллов)" in inv_reply.text
    assert ".0" not in inv_reply.text

    # 3. Saved metric values pluralize «баллы» and strip .0
    for raw_val, expected_fragment in (
        (1.0, "1 балл."),
        (2.0, "2 балла."),
        (5.0, "5 баллов."),
        (2.5, "2.5 балла."),
    ):
        monkeypatch.setattr(
            "application.dialog._checkin_helpers.tri.record_metric_and_triage",
            AsyncMock(
                return_value=SimpleNamespace(
                    value=raw_val,
                    triage=SimpleNamespace(level=TriageLevel.OK, patient_text="Ок."),
                )
            ),
        )
        ok_uow = cast(
            UnitOfWorkFactory,
            _MemoryUoWFactory(
                _MemorySession(get_map={(db_models.DialogState, patient_id): metric_state})
            ),
        )
        saved_reply = await handle_metric_value_text(
            ok_uow,
            clock,
            patient_id=patient_id,
            text=str(raw_val),
            base_url="https://example.test",
        )
        assert expected_fragment in saved_reply.text
        assert ".0" not in saved_reply.text

    # 4. Progress summary also pluralizes «баллы» and strips .0
    pat = SimpleNamespace(id=patient_id, timezone="UTC")
    metric_rows: list[object] = [
        (
            SimpleNamespace(measured_at=now, value=1.0),
            SimpleNamespace(title="Боль", unit="баллы"),
        ),
        (
            SimpleNamespace(measured_at=now, value=2.0),
            SimpleNamespace(title="Боль", unit="баллы"),
        ),
        (
            SimpleNamespace(measured_at=now, value=5.0),
            SimpleNamespace(title="Боль", unit="баллы"),
        ),
        (
            SimpleNamespace(measured_at=now, value=120.0),
            SimpleNamespace(title="Давление", unit="мм рт. ст."),
        ),
    ]
    prog_sess = _MemorySession(
        get_map={(db_models.Patient, patient_id): pat},
        scalars_queue=[[]],
        execute_queue=[metric_rows],
    )
    prog_txt = await get_patient_progress_text(
        cast(UnitOfWorkFactory, _MemoryUoWFactory(prog_sess)),
        clock,
        patient_id=patient_id,
    )
    assert "Боль: 1 балл" in prog_txt
    assert "Боль: 2 балла" in prog_txt
    assert "Боль: 5 баллов" in prog_txt
    assert "Давление: 120 мм рт. ст." in prog_txt
    assert "баллы" not in prog_txt


async def test_cb_med_names_uses_masculine_gender_agreement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = PatientId(uuid4())
    clock = MutableClock(datetime(2026, 12, 16, 13, 0, tzinfo=UTC))
    actor = bot_middlewares.ActorContext(
        telegram_user_id=555503,
        patient_id=patient_id,
        patient_pseudo_id=PatientPseudoId(uuid4()),
        patient_status="active",
        doctor_id=None,
    )
    uow_factory = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    monkeypatch.setattr(settings_handler, "toggle_medication_names", AsyncMock())

    session = FakeBotSession()
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    try:
        for cb_data, expected_status in (("s:med:1", "включён"), ("s:med:0", "выключен")):
            cb = CallbackQuery(
                id=f"cb-{cb_data}",
                from_user=User(id=555503, is_bot=False, first_name="Пациент"),
                chat_instance="ci-555503",
                data=cb_data,
                message=Message(
                    message_id=301,
                    date=clock.now(),
                    chat=Chat(id=555503, type="private"),
                    text="settings",
                ).as_(bot),
            ).as_(bot)
            await settings_handler.cb_med_names(cb, actor, uow_factory, clock)
            assert (
                session.sent_messages[-1].text == f"Показ названий препаратов: {expected_status}."
            )
    finally:
        await bot.session.close()


async def test_run_bot_polling_deletes_webhook_configures_redis_and_closes_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    # 1. _resolve_doctor_binder passes bounded timeouts & max_connections to Redis.from_url
    captured_redis_kwargs: dict[str, object] = {}
    orig_from_url = aioredis.Redis.from_url

    def _spy_from_url(url: str, **kwargs: object) -> object:
        captured_redis_kwargs.update(kwargs)
        return orig_from_url(url, **kwargs)

    monkeypatch.setattr(aioredis.Redis, "from_url", staticmethod(_spy_from_url))
    uow_factory = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    clock = MutableClock(datetime(2026, 12, 16, 13, 30, tzinfo=UTC))
    _, owned = _resolve_doctor_binder(
        uow_factory=uow_factory,
        clock=clock,
        settings=Settings(redis_url="redis://localhost:6379/0"),
        doctor_binder=None,
    )
    try:
        assert captured_redis_kwargs["socket_timeout"] == 3.0
        assert captured_redis_kwargs["socket_connect_timeout"] == 3.0
        assert captured_redis_kwargs["max_connections"] == 50
    finally:
        if owned is not None:
            await owned.aclose()

    # 2. run_bot polling deletes webhook before start_polling and shuts down resources in finally
    events: list[str] = []

    class _FakeEngine:
        async def dispose(self) -> None:
            events.append("engine.dispose")

    class _FakeBotSessionClose:
        async def close(self) -> None:
            events.append("bot.session.close")

    class _FakeBot:
        def __init__(self, *, token: str) -> None:
            del token
            self.session = _FakeBotSessionClose()

        async def set_my_commands(self, commands: object) -> None:
            del commands
            events.append("set_my_commands")

        async def delete_webhook(self, *, drop_pending_updates: bool) -> None:
            assert drop_pending_updates is False
            events.append("delete_webhook")

    class _FakeDispatcher:
        async def start_polling(self, bot: object) -> None:
            del bot
            events.append("start_polling")

    class _FakeBinder:
        async def bind_doctor_telegram(
            self, *, raw_token: str, telegram_chat_id: int
        ) -> DoctorBindResult:
            del raw_token, telegram_chat_id
            return DoctorBindResult(bound=True)

    monkeypatch.setattr(bot_main, "configure_logging", lambda _lvl: None)
    monkeypatch.setattr(bot_main, "create_engine", lambda _url: _FakeEngine())
    monkeypatch.setattr(bot_main, "create_session_factory", lambda _eng: object())
    monkeypatch.setattr(bot_main, "create_dispatcher", lambda **_kw: _FakeDispatcher())
    monkeypatch.setattr(bot_main, "Bot", _FakeBot)
    monkeypatch.setattr(
        worker_schedule_source,
        "shutdown",
        AsyncMock(side_effect=lambda: events.append("schedule_source.shutdown")),
    )
    monkeypatch.setattr(
        worker_broker,
        "shutdown",
        AsyncMock(side_effect=lambda: events.append("broker.shutdown")),
    )

    cfg = Settings(
        telegram_mode="polling",
        telegram_bot_token=SecretStr("123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"),
    )
    await bot_main.run_bot(cfg, doctor_binder=_FakeBinder())

    assert events.index("delete_webhook") < events.index("start_polling")
    assert "bot.session.close" in events
    assert "schedule_source.shutdown" in events
    assert "broker.shutdown" in events
    assert "engine.dispose" in events


async def test_def031_start_checkin_flow_clears_stale_dialog_on_early_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    clock = MutableClock(datetime(2026, 6, 1, 9, 0, tzinfo=UTC))
    patient_id = PatientId(uuid4())
    cleared_for: list[PatientId] = []

    async def _fake_clear(uow_factory: object, *, patient_id: PatientId) -> None:
        del uow_factory
        cleared_for.append(patient_id)

    monkeypatch.setattr(dialog_service, "clear_dialog_state", _fake_clear)
    monkeypatch.setattr(
        checkin_helpers,
        "load_active_plan_version",
        AsyncMock(return_value=None),
    )

    uow = cast(UnitOfWorkFactory, _MemoryUoWFactory(_MemorySession()))
    r_checkin = await start_checkin_flow(uow, clock, patient_id=patient_id, mode="checkin")
    r_visit = await start_checkin_flow(uow, clock, patient_id=patient_id, mode="visit")

    assert r_checkin.text == t("checkin_none")
    assert r_visit.text == t("checkin_none")
    assert cleared_for == [patient_id, patient_id]
