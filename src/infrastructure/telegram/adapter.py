from __future__ import annotations

from aiogram import Bot
from aiogram.exceptions import (
    AiogramError,
    TelegramAPIError,
    TelegramBadRequest,
    TelegramConflictError,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from application.ports.channel import (
    MAX_CALLBACK_DATA_BYTES,
    BotBlockedError,
    ChannelError,
    InlineButton,
    OutboundMessage,
    RateLimitError,
    TemporaryDeliveryError,
)
from domain.errors import ValidationError
from infrastructure.logging import get_logger

logger = get_logger(__name__)


def build_inline_keyboard(
    buttons: tuple[tuple[InlineButton, ...], ...],
) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    rows: list[list[InlineKeyboardButton]] = []
    for row in buttons:
        built_row: list[InlineKeyboardButton] = []
        for btn in row:
            if (
                btn.callback_data is not None
                and len(btn.callback_data.encode("utf-8")) > MAX_CALLBACK_DATA_BYTES
            ):
                raise ValidationError(
                    f"Button callback_data exceeds {MAX_CALLBACK_DATA_BYTES} UTF-8 bytes."
                )
            built_row.append(
                InlineKeyboardButton(
                    text=btn.text,
                    callback_data=btn.callback_data,
                    url=btn.url,
                )
            )
        rows.append(built_row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


class TelegramChannelAdapter:
    def __init__(self, bot: Bot, *, request_timeout: int = 10) -> None:
        self._bot = bot
        self._request_timeout = request_timeout

    async def send(self, *, chat_id: int, message: OutboundMessage) -> str | None:
        markup = build_inline_keyboard(message.buttons)
        try:
            sent = await self._bot.send_message(
                chat_id=chat_id,
                text=message.text,
                reply_markup=markup,
                parse_mode=message.parse_mode,
                request_timeout=self._request_timeout,
            )
        except TelegramRetryAfter as exc:
            logger.warning("telegram_rate_limited", retry_after=exc.retry_after)
            raise RateLimitError(
                "Telegram rate limit exceeded.",
                retry_after_sec=float(max(1, exc.retry_after)),
            ) from exc
        except TelegramForbiddenError as exc:
            logger.warning("telegram_bot_blocked")
            raise BotBlockedError("Telegram bot was blocked by user.") from exc
        except TelegramServerError as exc:
            logger.warning("telegram_server_error")
            raise TemporaryDeliveryError("Telegram server error.", status_code=502) from exc
        except TelegramNetworkError as exc:
            logger.warning("telegram_network_error")
            raise TemporaryDeliveryError("Telegram network error.", status_code=None) from exc
        except TelegramBadRequest as exc:
            logger.error("telegram_bad_request", error_type=type(exc).__name__)
            raise ChannelError("Telegram rejected message payload.") from exc
        except TelegramConflictError as exc:
            logger.warning("telegram_conflict_error", error_type=type(exc).__name__)
            raise TemporaryDeliveryError("Telegram conflict error.", status_code=409) from exc
        except TelegramAPIError as exc:
            logger.error("telegram_api_error", error_type=type(exc).__name__)
            raise ChannelError("Telegram API error.") from exc
        except AiogramError as exc:
            logger.error("telegram_client_error", error_type=type(exc).__name__)
            raise ChannelError("Telegram client error.") from exc

        return str(sent.message_id)


__all__ = ["TelegramChannelAdapter", "build_inline_keyboard"]
