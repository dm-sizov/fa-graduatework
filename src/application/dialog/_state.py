from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal, Protocol

from sqlalchemy import delete
from sqlalchemy.dialects import postgresql

from application.ports import InlineButton
from application.uow import UnitOfWorkFactory
from domain import ids
from infrastructure.clock import Clock
from infrastructure.db import models as m

CONSENT_TTL_MINUTES = 60
FLOW_TTL_MINUTES = 30
ASK_TTL_MINUTES = 120

SkipReasonCode = Literal["forgot", "inconvenient_time", "side_effect", "out_of_stock"]


@dataclass(frozen=True, slots=True)
class DialogReply:
    text: str
    buttons: tuple[tuple[InlineButton, ...], ...] = ()
    edit_message: bool = False
    reply_keyboard: Literal["none", "menu", "remove"] = "none"


@dataclass(frozen=True, slots=True)
class DoctorBindResult:
    bound: bool
    doctor_id: ids.DoctorId | None = None
    doctor_name: str | None = None


class DoctorBindPort(Protocol):
    """Порт привязки Telegram-чата врача по одноразовому токену."""

    async def bind_doctor_telegram(
        self, *, raw_token: str, telegram_chat_id: int
    ) -> DoctorBindResult: ...


async def get_active_dialog(
    uow_factory: UnitOfWorkFactory, clock: Clock, *, patient_id: ids.PatientId
) -> tuple[str, str, dict[str, object]] | None:
    """Возвращает активное состояние диалога пациента, если срок действия не истёк."""
    now = clock.now()
    async with uow_factory() as uow:
        row = await uow.session.get(m.DialogState, patient_id)
        if row is None or row.expires_at <= now:
            return None
        return (row.flow, row.step, dict(row.data))


async def upsert_dialog_state(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId,
    flow: str,
    step: str,
    data: Mapping[str, object],
    ttl_minutes: int = FLOW_TTL_MINUTES,
) -> None:
    now = clock.now()
    exp = now + timedelta(minutes=ttl_minutes)
    upd = {"flow": flow, "step": step, "data": dict(data), "expires_at": exp, "updated_at": now}
    async with uow_factory() as uow:
        stmt = postgresql.insert(m.DialogState).values(patient_id=patient_id, **upd)
        await uow.session.execute(
            stmt.on_conflict_do_update(index_elements=["patient_id"], set_=upd)
        )
        await uow.commit()


async def clear_dialog_state(uow_factory: UnitOfWorkFactory, *, patient_id: ids.PatientId) -> None:
    async with uow_factory() as uow:
        q = delete(m.DialogState).where(m.DialogState.patient_id == patient_id)
        await uow.session.execute(q)
        await uow.commit()


async def has_active_flow(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: ids.PatientId | None,
    flows: tuple[str, ...],
) -> bool:
    if patient_id is None:
        return False
    active = await get_active_dialog(uow_factory, clock, patient_id=patient_id)
    return active is not None and active[0] in flows
