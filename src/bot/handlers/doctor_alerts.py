from __future__ import annotations

import contextlib

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from application.escalations import ack_escalation
from application.uow import UnitOfWorkFactory
from bot.callbacks import EscalationAckCallback, parse_callback
from bot.handlers._common import CallbackPrefixFilter
from bot.middlewares import ActorContext
from domain.errors import InvalidStateTransitionError, NotFoundError, ValidationError
from domain.ids import EscalationId
from i18n import t
from infrastructure.clock import Clock


def _extract_escalation_id(callback: CallbackQuery, actor: ActorContext) -> EscalationId | None:
    if actor.doctor_id is None or not isinstance(callback.message, Message):
        return None
    if callback.message.chat.id != actor.telegram_user_id:
        return None
    try:
        parsed = parse_callback(callback.data or "")
    except ValidationError:
        return None
    return parsed.escalation_id if isinstance(parsed, EscalationAckCallback) else None


async def cb_escalation_ack(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    msg = callback.message
    esc_id = _extract_escalation_id(callback, actor)
    if esc_id is None or actor.doctor_id is None or not isinstance(msg, Message):
        if isinstance(msg, Message):
            await msg.answer(t("doctor_alert_forbidden"))
        return
    try:
        await ack_escalation(uow_factory, clock, escalation_id=esc_id, doctor_id=actor.doctor_id)
    except NotFoundError:
        await msg.answer(t("doctor_alert_forbidden"))
        return
    except InvalidStateTransitionError:
        await msg.answer("Уведомление уже закрыто.")
        return
    with contextlib.suppress(TelegramBadRequest):
        await msg.edit_reply_markup(reply_markup=None)
    await msg.answer(t("doctor_alert_acked"))


def build_router() -> Router:
    router = Router(name="doctor_alerts")
    router.callback_query.register(cb_escalation_ack, CallbackPrefixFilter("e:"))
    return router


__all__ = ["build_router", "cb_escalation_ack"]
