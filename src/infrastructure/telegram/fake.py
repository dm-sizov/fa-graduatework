from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from application.ports.channel import (
    MAX_CALLBACK_DATA_BYTES,
    BotBlockedError,
    OutboundMessage,
    RateLimitError,
    TemporaryDeliveryError,
)
from domain.errors import ValidationError


@dataclass(frozen=True, slots=True)
class SentRecord:
    chat_id: int
    message: OutboundMessage
    message_id: str


class FakeChannelAdapter:
    def __init__(self) -> None:
        self.sent: list[SentRecord] = []
        self._faults: deque[Exception | None] = deque()

    def inject_fault(self, exc: Exception) -> None:
        self._faults.append(exc)

    def inject_rate_limit(self, retry_after_sec: float = 15.0) -> None:
        self._faults.append(RateLimitError("Injected rate limit.", retry_after_sec=retry_after_sec))

    def inject_server_error(self, status_code: int = 502) -> None:
        self._faults.append(
            TemporaryDeliveryError("Injected server error.", status_code=status_code)
        )

    def inject_bot_blocked(self) -> None:
        self._faults.append(BotBlockedError("Injected bot blocked."))

    def inject_success(self) -> None:
        self._faults.append(None)

    def clear(self) -> None:
        self.sent.clear()
        self._faults.clear()

    async def send(self, *, chat_id: int, message: OutboundMessage) -> str | None:
        for row in message.buttons:
            for btn in row:
                if (
                    btn.callback_data is not None
                    and len(btn.callback_data.encode("utf-8")) > MAX_CALLBACK_DATA_BYTES
                ):
                    raise ValidationError(
                        f"Button callback_data exceeds {MAX_CALLBACK_DATA_BYTES} UTF-8 bytes."
                    )

        if self._faults:
            fault = self._faults.popleft()
            if fault is not None:
                raise fault

        message_id = f"fake-{len(self.sent) + 1}"
        self.sent.append(SentRecord(chat_id=chat_id, message=message, message_id=message_id))
        return message_id


__all__ = ["FakeChannelAdapter", "SentRecord"]
