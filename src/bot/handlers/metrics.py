from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from application.dialog import (
    DialogReply,
    clear_dialog_state,
    handle_metric_value_text,
    select_metric_callback,
    start_metrics_flow,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from bot.callbacks import MetricSelectCallback, parse_callback
from bot.handlers._common import (
    ActiveDialogFlowFilter,
    CallbackPrefixFilter,
    PlainTextFilter,
    reply_with_dialog,
    require_active_patient,
)
from bot.middlewares import ActorContext
from domain.errors import ValidationError
from i18n import t
from infrastructure.clock import Clock
from infrastructure.config import Settings


def _parse_metric_cb(raw: str | None) -> MetricSelectCallback | None:
    try:
        parsed = parse_callback(raw or "")
    except ValidationError:
        return None
    return parsed if isinstance(parsed, MetricSelectCallback) else None


async def cmd_metrics(
    message: Message, actor: ActorContext, uow_factory: UnitOfWorkFactory
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    await clear_dialog_state(uow_factory, patient_id=patient_id)
    reply = await start_metrics_flow(uow_factory, patient_id=patient_id)
    await reply_with_dialog(message, reply)


async def cb_metric_select(
    callback: CallbackQuery,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
) -> None:
    patient_id, err = require_active_patient(actor)
    parsed = _parse_metric_cb(callback.data)
    if patient_id is None or parsed is None:
        reply = DialogReply(text=err or t("error_unauthorized_callback"))
    else:
        reply = await select_metric_callback(
            uow_factory, clock, patient_id=patient_id, metric_idx=parsed.metric_idx
        )
    await reply_with_dialog(callback, reply)


async def msg_metric_value(
    message: Message,
    actor: ActorContext,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    dispatcher: TaskDispatcher,
    settings: Settings,
) -> None:
    patient_id, err = require_active_patient(actor)
    if patient_id is None:
        await message.answer(err or t("error_not_registered"))
        return
    reply = await handle_metric_value_text(
        uow_factory,
        clock,
        patient_id=patient_id,
        text=message.text or "",
        base_url=settings.app_base_url,
        dispatcher=dispatcher,
    )
    await reply_with_dialog(message, reply)


def build_router() -> Router:
    router = Router(name="metrics")
    router.message.register(cmd_metrics, Command("metrics"))
    router.callback_query.register(cb_metric_select, CallbackPrefixFilter("m:"))
    router.message.register(
        msg_metric_value, PlainTextFilter(), ActiveDialogFlowFilter(("metric",))
    )
    return router


__all__ = ["build_router", "cb_metric_select", "cmd_metrics", "msg_metric_value"]
