from __future__ import annotations

import re

from aiogram import Router
from aiogram.filters import BaseFilter
from aiogram.types import Message

from application.dialog import check_red_flag_text, handle_red_flag_preemption
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.middlewares import ActorContext
from infrastructure.clock import Clock
from infrastructure.config import Settings

_KNOWN_BOT_COMMANDS: frozenset[str] = frozenset(
    {
        "start",
        "plan",
        "checkin",
        "visit",
        "metrics",
        "faq",
        "ask",
        "progress",
        "settings",
        "pause",
        "stop",
        "delete",
        "help",
        "cancel",
    }
)
_SLASH_COMMAND_RE: re.Pattern[str] = re.compile(
    r"^/(?P<cmd>[A-Za-z][A-Za-z0-9_]*)(?:@[A-Za-z0-9_]+)?(?:\s+(?P<rest>.*))?$",
    re.DOTALL,
)


def _extract_red_flag_candidate(raw: str) -> str:
    """Извлекает текст для проверки красных флагов, включая аргументы и неизвестные /-команды."""
    stripped = raw.strip()
    if not stripped:
        return ""
    if not stripped.startswith("/"):
        return stripped
    match = _SLASH_COMMAND_RE.match(stripped)
    if match is not None and match.group("cmd").lower() in _KNOWN_BOT_COMMANDS:
        return (match.group("rest") or "").strip()
    return stripped.lstrip("/").strip()


class RedFlagTextFilter(BaseFilter):
    """Перехватывает текст, аргументы команд и подписи фото при обнаружении красных флагов."""

    async def __call__(
        self,
        message: Message,
        actor: ActorContext,
        uow_factory: UnitOfWorkFactory,
    ) -> bool:
        raw = message.text or message.caption or ""
        candidate = _extract_red_flag_candidate(raw)
        if not candidate:
            return False
        matched, _ = await check_red_flag_text(
            uow_factory, patient_id=actor.patient_id, text=candidate
        )
        return matched


async def handle_red_flag_message(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
    settings: Settings,
) -> None:
    """Прерывает активный диалог и немедленно отправляет экстренную инструкцию."""
    raw = message.text or message.caption or ""
    candidate = _extract_red_flag_candidate(raw) or raw
    text = await handle_red_flag_preemption(
        uow_factory,
        clock,
        patient_id=actor.patient_id,
        patient_status=actor.patient_status,
        text=candidate,
        base_url=settings.app_base_url,
        dispatcher=dispatcher,
    )
    await message.answer(text)


def build_router() -> Router:
    router = Router(name="red_flag_guard")
    router.message.register(handle_red_flag_message, RedFlagTextFilter())
    return router


__all__ = ["RedFlagTextFilter", "build_router", "handle_red_flag_message"]
