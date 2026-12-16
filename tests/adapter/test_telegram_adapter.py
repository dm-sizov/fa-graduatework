from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import structlog
from aiogram import Bot, Dispatcher
from aiogram.exceptions import (
    AiogramError,
    TelegramBadRequest,
    TelegramConflictError,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardMarkup
from aiohttp.test_utils import TestClient, TestServer

from application.ports import (
    BotBlockedError,
    ChannelError,
    InlineButton,
    OutboundMessage,
    RateLimitError,
    TemporaryDeliveryError,
)
from bot.main import create_webhook_app, verify_webhook_secret
from domain.errors import ValidationError
from i18n import t
from infrastructure.logging import scrub_sensitive_fields
from infrastructure.telegram import FakeChannelAdapter, TelegramChannelAdapter

DUMMY_METHOD = SendMessage(chat_id=1, text="x")
SENTINEL_CHAT_ID = 987654321
SENTINEL_TEXT = "SENSITIVE_PATIENT_MESSAGE_BODY_42"


def _make_mock_bot() -> Bot:
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11")
    return bot


async def test_telegram_adapter_sends_message_and_builds_keyboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = _make_mock_bot()
    send_mock = AsyncMock(return_value=SimpleNamespace(message_id=777))
    monkeypatch.setattr(bot, "send_message", send_mock)

    adapter = TelegramChannelAdapter(bot, request_timeout=12)
    msg = OutboundMessage(
        text="Напоминание по плану",
        buttons=(
            (
                InlineButton(
                    text=t("btn_taken"), callback_data="r:0123456789abcdef0123456789abcdef:t"
                ),
                InlineButton(text="Открыть", url="https://example.test/patients/1"),
            ),
        ),
        parse_mode="HTML",
    )

    msg_id = await adapter.send(chat_id=SENTINEL_CHAT_ID, message=msg)
    assert msg_id == "777"
    send_mock.assert_awaited_once()
    kwargs = send_mock.call_args.kwargs
    assert kwargs["chat_id"] == SENTINEL_CHAT_ID
    assert kwargs["text"] == "Напоминание по плану"
    assert kwargs["parse_mode"] == "HTML"
    assert kwargs["request_timeout"] == 12
    assert isinstance(kwargs["reply_markup"], InlineKeyboardMarkup)
    assert len(kwargs["reply_markup"].inline_keyboard[0]) == 2
    await bot.session.close()


@pytest.mark.parametrize("bad_cb", ["a" * 65, "я" * 33])
async def test_telegram_adapter_rejects_oversized_callback_before_api(
    bad_cb: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValidationError):
        InlineButton(text="Кнопка", callback_data=bad_cb)

    # Проверяем защитный барьер в адаптере даже при обходе __post_init__
    bot = _make_mock_bot()
    send_mock = AsyncMock()
    monkeypatch.setattr(bot, "send_message", send_mock)
    adapter = TelegramChannelAdapter(bot)

    forged_btn = InlineButton(text="Кнопка", callback_data="c:ok")
    object.__setattr__(forged_btn, "callback_data", bad_cb)
    msg = OutboundMessage(text="Текст", buttons=((forged_btn,),))

    with pytest.raises(ValidationError):
        await adapter.send(chat_id=SENTINEL_CHAT_ID, message=msg)
    send_mock.assert_not_awaited()
    await bot.session.close()


async def test_telegram_adapter_maps_errors_and_logs_zero_pii(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = _make_mock_bot()
    adapter = TelegramChannelAdapter(bot)
    msg = OutboundMessage(text=SENTINEL_TEXT)

    cases: list[tuple[Exception, type[ChannelError], float | None, int | None]] = [
        (
            TelegramRetryAfter(DUMMY_METHOD, f"Too Many Requests {SENTINEL_TEXT}", retry_after=17),
            RateLimitError,
            17.0,
            None,
        ),
        (
            TelegramServerError(DUMMY_METHOD, f"Bad Gateway {SENTINEL_CHAT_ID}"),
            TemporaryDeliveryError,
            None,
            502,
        ),
        (
            TelegramNetworkError(DUMMY_METHOD, f"Timeout {SENTINEL_TEXT}"),
            TemporaryDeliveryError,
            None,
            None,
        ),
        (
            TelegramForbiddenError(DUMMY_METHOD, f"Blocked by user {SENTINEL_CHAT_ID}"),
            BotBlockedError,
            None,
            None,
        ),
        (
            TelegramBadRequest(DUMMY_METHOD, f"Bad request {SENTINEL_TEXT}"),
            ChannelError,
            None,
            None,
        ),
        (
            TelegramConflictError(DUMMY_METHOD, f"Conflict {SENTINEL_TEXT}"),
            TemporaryDeliveryError,
            None,
            409,
        ),
        (
            TelegramNotFound(DUMMY_METHOD, f"Not found {SENTINEL_CHAT_ID}"),
            ChannelError,
            None,
            None,
        ),
        (
            TelegramUnauthorizedError(DUMMY_METHOD, f"Unauthorized {SENTINEL_TEXT}"),
            ChannelError,
            None,
            None,
        ),
        (
            TelegramMigrateToChat(
                DUMMY_METHOD,
                f"Migrated {SENTINEL_CHAT_ID}",
                migrate_to_chat_id=12345,
            ),
            ChannelError,
            None,
            None,
        ),
        (
            AiogramError(f"Generic SDK failure {SENTINEL_TEXT}"),
            ChannelError,
            None,
            None,
        ),
    ]

    with structlog.testing.capture_logs() as logs:
        monkeypatch.setattr(
            bot,
            "send_message",
            AsyncMock(return_value=SimpleNamespace(message_id=999)),
        )
        assert await adapter.send(chat_id=SENTINEL_CHAT_ID, message=msg) == "999"

        for raw_exc, expected_type, expected_retry, expected_status in cases:
            monkeypatch.setattr(bot, "send_message", AsyncMock(side_effect=raw_exc))
            with pytest.raises(expected_type) as exc_info:
                await adapter.send(chat_id=SENTINEL_CHAT_ID, message=msg)
            if isinstance(exc_info.value, RateLimitError) and expected_retry is not None:
                assert exc_info.value.retry_after_sec == expected_retry
            if isinstance(exc_info.value, TemporaryDeliveryError):
                assert exc_info.value.status_code == expected_status

    assert len(logs) == len(cases)
    scrubbed = [scrub_sensitive_fields(None, "", dict(entry)) for entry in logs]
    for serialized in (repr(logs), repr(scrubbed)):
        assert str(SENTINEL_CHAT_ID) not in serialized
        assert SENTINEL_TEXT not in serialized
    await bot.session.close()


async def test_fake_channel_adapter_records_sends_and_replays_faults() -> None:
    fake = FakeChannelAdapter()
    fake.inject_rate_limit(retry_after_sec=19.0)
    fake.inject_server_error(status_code=503)
    fake.inject_bot_blocked()
    fake.inject_success()

    msg = OutboundMessage(text="Привет")

    with pytest.raises(RateLimitError) as rl:
        await fake.send(chat_id=101, message=msg)
    assert rl.value.retry_after_sec == 19.0

    with pytest.raises(TemporaryDeliveryError) as srv:
        await fake.send(chat_id=101, message=msg)
    assert srv.value.status_code == 503

    with pytest.raises(BotBlockedError):
        await fake.send(chat_id=101, message=msg)

    msg_id = await fake.send(chat_id=101, message=msg)
    assert msg_id == "fake-1"
    assert len(fake.sent) == 1
    assert fake.sent[0].chat_id == 101
    assert fake.sent[0].message == msg


def test_verify_webhook_secret_fail_closed() -> None:
    assert verify_webhook_secret("secret-123", "secret-123") is True
    assert verify_webhook_secret("wrong", "secret-123") is False
    assert verify_webhook_secret("", "secret-123") is False
    assert verify_webhook_secret(None, "secret-123") is False
    assert verify_webhook_secret("", "") is False
    assert verify_webhook_secret("anything", "") is False


async def test_webhook_app_rejects_empty_and_invalid_secrets_and_accepts_valid() -> None:
    dp = Dispatcher()
    bot = _make_mock_bot()

    with pytest.raises(ValueError, match="secret_token"):
        create_webhook_app(dp, bot, secret_token="")

    with pytest.raises(ValueError, match="secret_token"):
        create_webhook_app(dp, bot, secret_token="   ")

    app = create_webhook_app(dp, bot, secret_token="expected-webhook-secret")
    async with TestClient(TestServer(app)) as client:
        resp_missing = await client.post("/webhook/telegram", json={"update_id": 1})
        assert resp_missing.status == 401

        resp_wrong = await client.post(
            "/webhook/telegram",
            json={"update_id": 2},
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
        )
        assert resp_wrong.status == 401

        resp_ok = await client.post(
            "/webhook/telegram",
            json={
                "update_id": 3,
                "message": {
                    "message_id": 1,
                    "date": 1700000000,
                    "chat": {"id": 1, "type": "private"},
                    "text": "hi",
                },
            },
            headers={"X-Telegram-Bot-Api-Secret-Token": "expected-webhook-secret"},
        )
        assert resp_ok.status == 200

    await bot.session.close()
