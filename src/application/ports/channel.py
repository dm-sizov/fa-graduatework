from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from domain.errors import DomainError, ValidationError

MAX_CALLBACK_DATA_BYTES: int = 64
MAX_MESSAGE_TEXT_LEN: int = 4096

ParseMode = Literal["HTML", "MarkdownV2"]


@dataclass(frozen=True, slots=True)
class InlineButton:
    """Кнопка inline-клавиатуры (строго либо callback_data, либо url)."""

    text: str
    callback_data: str | None = None
    url: str | None = None

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValidationError("Button text must not be empty.")
        if (self.callback_data is None) == (self.url is None):
            raise ValidationError("Button must specify exactly one of callback_data or url.")
        if self.callback_data is not None:
            if not self.callback_data:
                raise ValidationError("Button callback_data must not be empty.")
            if len(self.callback_data.encode("utf-8")) > MAX_CALLBACK_DATA_BYTES:
                raise ValidationError(
                    f"Button callback_data exceeds {MAX_CALLBACK_DATA_BYTES} UTF-8 bytes."
                )
        if self.url is not None and not self.url.startswith(("https://", "http://")):
            raise ValidationError("Button url must start with https:// or http://.")


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    """Исходящее сообщение канала без привязки к Telegram SDK и chat_id."""

    text: str
    buttons: tuple[tuple[InlineButton, ...], ...] = ()
    parse_mode: ParseMode | None = None

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValidationError("Outbound message text must not be empty.")
        if len(self.text) > MAX_MESSAGE_TEXT_LEN:
            raise ValidationError(
                f"Outbound message text exceeds {MAX_MESSAGE_TEXT_LEN} characters."
            )
        if self.parse_mode is not None and self.parse_mode not in ("HTML", "MarkdownV2"):
            raise ValidationError(f"Unsupported parse_mode: {self.parse_mode!r}.")


def to_outbox_payload(message: OutboundMessage) -> dict[str, object]:
    return {
        "text": message.text,
        "buttons": [
            [
                {
                    "text": btn.text,
                    "callback_data": btn.callback_data,
                    "url": btn.url,
                }
                for btn in row
            ]
            for row in message.buttons
        ],
        "parse_mode": message.parse_mode,
    }


def _parse_button(raw: object) -> InlineButton:
    if not isinstance(raw, Mapping):
        raise ValidationError("Outbox button entry must be a mapping.")
    allowed_keys = {"text", "callback_data", "url"}
    extra_keys = set(raw.keys()) - allowed_keys
    if extra_keys:
        raise ValidationError(f"Unexpected outbox button keys: {sorted(extra_keys)}.")

    text = raw.get("text")
    cb = raw.get("callback_data")
    url = raw.get("url")
    if not isinstance(text, str):
        raise ValidationError("Outbox button text must be a string.")
    if cb is not None and not isinstance(cb, str):
        raise ValidationError("Outbox button callback_data must be a string or null.")
    if url is not None and not isinstance(url, str):
        raise ValidationError("Outbox button url must be a string or null.")
    return InlineButton(text=text, callback_data=cb, url=url)


def outbound_message_from_payload(payload: Mapping[str, object]) -> OutboundMessage:
    allowed_keys = {"text", "buttons", "parse_mode"}
    extra_keys = set(payload.keys()) - allowed_keys
    if extra_keys:
        raise ValidationError(f"Unexpected outbox payload keys: {sorted(extra_keys)}.")

    text = payload.get("text")
    if not isinstance(text, str):
        raise ValidationError("Outbox payload 'text' must be a string.")

    raw_parse_mode = payload.get("parse_mode")
    parse_mode: ParseMode | None
    if raw_parse_mode is None:
        parse_mode = None
    elif raw_parse_mode == "HTML":
        parse_mode = "HTML"
    elif raw_parse_mode == "MarkdownV2":
        parse_mode = "MarkdownV2"
    else:
        raise ValidationError("Outbox payload 'parse_mode' must be HTML, MarkdownV2, or null.")

    raw_buttons = payload.get("buttons", ())
    if not isinstance(raw_buttons, (list, tuple)):
        raise ValidationError("Outbox payload 'buttons' must be a list of button rows.")

    rows: list[tuple[InlineButton, ...]] = []
    for raw_row in raw_buttons:
        if not isinstance(raw_row, (list, tuple)):
            raise ValidationError("Outbox button row must be a list.")
        rows.append(tuple(_parse_button(item) for item in raw_row))

    return OutboundMessage(text=text, buttons=tuple(rows), parse_mode=parse_mode)


class ChannelError(DomainError):
    default_code = "CHANNEL_ERROR"


class RateLimitError(ChannelError):
    """Ограничение частоты отправки (HTTP 429)."""

    default_code = "CHANNEL_RATE_LIMITED"

    def __init__(
        self,
        message: str,
        *,
        retry_after_sec: float = 1.0,
        code: str | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)
        try:
            parsed = float(retry_after_sec)
        except (TypeError, ValueError, OverflowError):
            parsed = 1.0
        self.retry_after_sec: float = max(1.0, parsed) if math.isfinite(parsed) else 1.0


class TemporaryDeliveryError(ChannelError):
    """Временная ошибка доставки (5xx или сетевой сбой)."""

    default_code = "CHANNEL_TEMPORARY_ERROR"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)
        self.status_code: int | None = status_code


class BotBlockedError(ChannelError):
    """Пользователь заблокировал бота (HTTP 403)."""

    default_code = "CHANNEL_BOT_BLOCKED"


class ChannelAdapter(Protocol):
    async def send(self, *, chat_id: int, message: OutboundMessage) -> str | None: ...


__all__ = [
    "MAX_CALLBACK_DATA_BYTES",
    "MAX_MESSAGE_TEXT_LEN",
    "BotBlockedError",
    "ChannelAdapter",
    "ChannelError",
    "InlineButton",
    "OutboundMessage",
    "ParseMode",
    "RateLimitError",
    "TemporaryDeliveryError",
    "outbound_message_from_payload",
    "to_outbox_payload",
]
