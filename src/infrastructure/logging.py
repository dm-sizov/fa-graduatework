from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime
from uuid import UUID

import structlog
from pydantic import SecretStr
from structlog.typing import EventDict, WrappedLogger

_CORRELATION_ID: ContextVar[str | None] = ContextVar("correlation_id", default=None)

REDACTED_VALUE = "[REDACTED]"
_URL_CREDENTIALS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+@)")
_TELEGRAM_BOT_TOKEN_RE = re.compile(r"(/bot)\d+:[A-Za-z0-9_-]+")
_AUTH_HEADER_TOKEN_RE = re.compile(
    r"(\b(?:Bearer|Api-Key)\b[:\s]+)([^\s,'\";]+)",
    re.IGNORECASE,
)

FORBIDDEN_LOG_KEYS: frozenset[str] = frozenset(
    {
        "telegram_user_id",
        "telegram_chat_id",
        "telegram_id",
        "tg_id",
        "chat_id",
        "display_name",
        "full_name",
        "patient_name",
        "first_name",
        "last_name",
        "username",
        "phone",
        "phone_number",
        "email",
        "password",
        "password_hash",
        "token",
        "token_hash",
        "csrf_token",
        "secret",
        "webhook_secret",
        "api_key",
        "authorization",
        "cookie",
        "set_cookie",
        "body",
        "message",
        "message_text",
        "caption",
        "text",
        "free_text",
        "raw_text",
        "answers",
        "content",
        "prompt",
        "llm_input",
        "llm_output",
    }
)

FORBIDDEN_KEY_SUBSTRINGS: tuple[str, ...] = (
    "telegram_user",
    "telegram_chat",
    "telegram_id",
    "tg_id",
    "password",
    "secret",
    "token",
    "api_key",
    "cookie",
    "authorization",
    "display_name",
    "full_name",
    "message_text",
)


def get_correlation_id() -> str | None:
    return _CORRELATION_ID.get()


def set_correlation_id(correlation_id: str | None) -> Token[str | None]:
    return _CORRELATION_ID.set(correlation_id)


def reset_correlation_id(token: Token[str | None]) -> None:
    _CORRELATION_ID.reset(token)


@contextmanager
def bind_correlation_id(correlation_id: str) -> Iterator[None]:
    token = set_correlation_id(correlation_id)
    try:
        yield
    finally:
        reset_correlation_id(token)


def _is_forbidden_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    if normalized in FORBIDDEN_LOG_KEYS:
        return True
    return any(part in normalized for part in FORBIDDEN_KEY_SUBSTRINGS)


def _scrub_value(value: object) -> object:
    if isinstance(value, SecretStr):
        return REDACTED_VALUE
    if isinstance(value, str):
        scrubbed = _URL_CREDENTIALS_RE.sub(rf"\1{REDACTED_VALUE}@", value)
        scrubbed = _TELEGRAM_BOT_TOKEN_RE.sub(rf"\1{REDACTED_VALUE}", scrubbed)
        return _AUTH_HEADER_TOKEN_RE.sub(rf"\1{REDACTED_VALUE}", scrubbed)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {
            str(k): REDACTED_VALUE if _is_forbidden_key(str(k)) else _scrub_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_value(item) for item in value)
    return value


def inject_correlation_id(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    correlation_id = _CORRELATION_ID.get()
    if correlation_id is not None and "correlation_id" not in event_dict:
        event_dict["correlation_id"] = correlation_id
    return event_dict


def scrub_sensitive_fields(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    for key in list(event_dict.keys()):
        if _is_forbidden_key(key):
            event_dict[key] = REDACTED_VALUE
        else:
            event_dict[key] = _scrub_value(event_dict[key])
    return event_dict


def configure_logging(level: str = "INFO") -> None:
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    shared_processors: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        inject_correlation_id,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        scrub_sensitive_fields,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(name)
    return logger


__all__ = [
    "FORBIDDEN_LOG_KEYS",
    "REDACTED_VALUE",
    "bind_correlation_id",
    "configure_logging",
    "get_correlation_id",
    "get_logger",
    "inject_correlation_id",
    "reset_correlation_id",
    "scrub_sensitive_fields",
    "set_correlation_id",
]
