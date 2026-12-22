"""Идемпотентный скрипт наполнения демонстрационной БД синтетическими данными."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select, update
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from application.auth import create_doctor
from application.onboarding import create_patient_and_invite
from application.plans import CreatePlanVersionCommand, create_plan_version, import_system_protocols
from application.uow import UnitOfWorkFactory
from domain.errors import DomainError
from domain.ids import DoctorId, PatientId, PlanItemId, PlanVersionId, ProtocolTemplateId
from domain.protocol import ConditionSource, ProtocolSpec
from domain.schedule import materialize_occurrences
from domain.triage import TriageInputs, ValueBound, evaluate_triage
from infrastructure.clock import Clock, SystemClock
from infrastructure.config import Settings
from infrastructure.db.models import (
    AdherenceEvent,
    CheckinDef,
    CheckinResponse,
    Consent,
    Consultation,
    ConsultationMessage,
    Doctor,
    Escalation,
    MetricDef,
    MetricEntry,
    Patient,
    PlanItem,
    ProtocolTemplate,
    ReminderOccurrence,
    TriageSession,
)
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.protocol_files import load_protocol_file

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
DEFAULT_PROTOCOLS_DIR: Path = REPO_ROOT / "protocols"
ALLOWED_APP_ENVS: tuple[str, ...] = ("dev", "test", "demo")
ALLOWED_DB_MARKERS: tuple[str, ...] = ("demo", "dev", "test", "adherence")
MIN_PASSCODE_LEN: int = 8
MAX_PASSCODE_LEN: int = 128

_DEMO_DOCTORS: tuple[tuple[str, str, bool], ...] = (
    ("doctor1@demo.local", "Власова Марина Сергеевна", True),
    ("doctor2@demo.local", "Данилов Олег Николаевич", False),
)


class SeedGuardError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SeedSummary:
    database_name: str
    protocols_loaded: int
    protocols_inserted: int
    doctors_created: int
    doctors_skipped: int
    patients_created: int
    patients_skipped: int


@dataclass(frozen=True, slots=True)
class _ActivePatientBlueprint:
    tag: str
    doctor_email: str
    display_name: str
    protocol_slug: str
    telegram_user_id: int
    history_days: int
    plan_change_note: str
    action_cycle: tuple[Literal["taken", "skipped", "missed"], ...]
    closed_outcome: Literal["remote_resolved", "plan_changed", "visit_required"]
    closed_age_hours: int
    closed_age_minutes: int
    closed_response_minutes: int
    closed_patient_msg: str
    closed_doctor_msg: str
    has_open_consultation: bool
    open_patient_msg: str
    escalation_reason: Literal["miss_streak", "red_flag"] | None
    escalation_status: Literal["open", "ack"] | None
    escalation_dedup_key: str | None


_ACTIVE_PATIENTS: tuple[_ActivePatientBlueprint, ...] = (
    _ActivePatientBlueprint(
        tag="101",
        doctor_email="doctor1@demo.local",
        display_name="Кудрявцева Н.С. (№101)",
        protocol_slug="post_op_recovery",
        telegram_user_id=910001,
        history_days=10,
        plan_change_note=(
            "План наблюдения после выписки: перевязки и ежедневный контроль самочувствия."
        ),
        action_cycle=(
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "skipped",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "missed",
            "taken",
            "taken",
        ),
        closed_outcome="remote_resolved",
        closed_age_hours=53,
        closed_age_minutes=15,
        closed_response_minutes=25,
        closed_patient_msg=(
            "Сегодня поменяла повязку, шов немного тянет, но не болит. Это нормально?"
        ),
        closed_doctor_msg=(
            "Если нет покраснения, выделений и температуры, лёгкое натяжение на этом этапе "
            "допустимо. Продолжайте обработку по памятке и отмечайте самочувствие вечером."
        ),
        has_open_consultation=True,
        open_patient_msg=(
            "К вечеру поднялась температура до 37,5 и край шва чуть покраснел. "
            "Стоит показаться раньше записи?"
        ),
        escalation_reason=None,
        escalation_status=None,
        escalation_dedup_key=None,
    ),
    _ActivePatientBlueprint(
        tag="102",
        doctor_email="doctor1@demo.local",
        display_name="Гришин А.В. (№102)",
        protocol_slug="hypertension_chronic",
        telegram_user_id=910002,
        history_days=10,
        plan_change_note="Базовый план контроля АД и пульса утром и вечером.",
        action_cycle=(
            "taken",
            "taken",
            "taken",
            "missed",
            "taken",
            "taken",
            "taken",
            "taken",
            "skipped",
            "taken",
            "taken",
            "taken",
            "missed",
            "missed",
            "missed",
            "taken",
            "taken",
        ),
        closed_outcome="plan_changed",
        closed_age_hours=76,
        closed_age_minutes=40,
        closed_response_minutes=18,
        closed_patient_msg=(
            "С работы часто возвращаюсь только к девяти, поэтому вечерний замер до 20:30 "
            "не всегда успеваю сделать."
        ),
        closed_doctor_msg=(
            "Поняла, сдвинем вечернее напоминание на более позднее время, чтобы вам было "
            "удобнее измерять давление дома."
        ),
        has_open_consultation=False,
        open_patient_msg="",
        escalation_reason="miss_streak",
        escalation_status="open",
        escalation_dedup_key="seed:miss_streak:102",
    ),
    _ActivePatientBlueprint(
        tag="103",
        doctor_email="doctor1@demo.local",
        display_name="Терентьев Д.М. (№103)",
        protocol_slug="antibiotic_course",
        telegram_user_id=910003,
        history_days=7,
        plan_change_note="План приёма курса антибактериальной терапии и контроля переносимости.",
        action_cycle=(
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "skipped",
            "taken",
        ),
        closed_outcome="visit_required",
        closed_age_hours=28,
        closed_age_minutes=20,
        closed_response_minutes=12,
        closed_patient_msg=(
            "После обеда сильно высыпало на предплечьях, кожа зудит, температура уже 39,1."
        ),
        closed_doctor_msg=(
            "Сыпь на фоне высокой температуры требует срочного очного осмотра. Обратитесь за "
            "неотложной помощью или вызовите скорую (103 / 112), следующий приём отложите до "
            "решения врача."
        ),
        has_open_consultation=False,
        open_patient_msg="",
        escalation_reason="red_flag",
        escalation_status="ack",
        escalation_dedup_key="seed:red_flag:103",
    ),
    _ActivePatientBlueprint(
        tag="201",
        doctor_email="doctor2@demo.local",
        display_name="Сафонова О.Г. (№201)",
        protocol_slug="hypertension_chronic",
        telegram_user_id=920001,
        history_days=10,
        plan_change_note="Плановый амбулаторный контроль АД после коррекции терапии.",
        action_cycle=(
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "taken",
            "missed",
            "taken",
            "taken",
            "taken",
            "taken",
            "skipped",
            "taken",
            "taken",
        ),
        closed_outcome="remote_resolved",
        closed_age_hours=99,
        closed_age_minutes=10,
        closed_response_minutes=20,
        closed_patient_msg=(
            "Последнюю неделю по утрам тонометр показывает примерно 125-128 на 80, "
            "голова не болит, чувствую себя спокойно."
        ),
        closed_doctor_msg=(
            "Показатели хорошие, продолжайте измерять давление в привычном режиме. "
            "На плановом приёме сверим дневник за две недели."
        ),
        has_open_consultation=False,
        open_patient_msg="",
        escalation_reason=None,
        escalation_status=None,
        escalation_dedup_key=None,
    ),
)

_INVITED_PATIENT_DOCTOR_EMAIL: str = "doctor1@demo.local"
_INVITED_PATIENT_NAME: str = "Ларина Е.П. (№104)"
_INVITED_PATIENT_PROTOCOL: str = "post_op_recovery"


_DEFAULT_DEMO_DOCTOR_PASSCODE: str = "DemoDoctor2026!"


def _resolve_doctor_passcode(cli_value: str | None) -> str:
    if cli_value is not None:
        passcode = cli_value
    else:
        env_value = os.environ.get("DEMO_DOCTOR_PASSWORD")
        passcode = (
            env_value
            if (env_value is not None and env_value.strip() != "")
            else _DEFAULT_DEMO_DOCTOR_PASSCODE
        )
    if not (MIN_PASSCODE_LEN <= len(passcode) <= MAX_PASSCODE_LEN) or passcode.strip() == "":
        raise SeedGuardError(
            "Doctor passcode length must be between 8 and 128 non-blank characters."
        )
    return passcode


def guard_demo_environment(
    *,
    app_env: str,
    allow_demo_seed: bool,
    database_url: str,
    allow_non_demo: bool = False,
) -> str:
    """Проверяет тройной защитный барьер до установления соединения."""
    normalized_env = app_env.strip().lower()
    if normalized_env == "prod":
        raise SeedGuardError("Seeding is forbidden when APP_ENV=prod (cannot be overridden).")
    if normalized_env not in ALLOWED_APP_ENVS:
        raise SeedGuardError(
            f"APP_ENV must be one of {', '.join(ALLOWED_APP_ENVS)} for demo seeding."
        )
    if not allow_demo_seed:
        raise SeedGuardError("ALLOW_DEMO_SEED=true is required to run demo seeding.")

    try:
        parsed_url = make_url(database_url)
    except ArgumentError:
        raise SeedGuardError("DATABASE_URL could not be parsed.") from None

    db_name = (parsed_url.database or "").strip()
    if not db_name:
        raise SeedGuardError("DATABASE_URL must contain a non-empty database name.")

    lower_db = db_name.lower()
    if not allow_non_demo and not any(marker in lower_db for marker in ALLOWED_DB_MARKERS):
        raise SeedGuardError(
            f"Database name {db_name!r} does not look like a demo/dev/test database; "
            "pass --allow-non-demo to confirm outside prod."
        )
    return db_name


def _build_triage_bounds(spec: ProtocolSpec) -> dict[tuple[ConditionSource, str], ValueBound]:
    bounds: dict[tuple[ConditionSource, str], ValueBound] = {}
    for metric in spec.metrics:
        bounds[(ConditionSource.METRIC, metric.key)] = ValueBound(
            min_value=metric.min_value,
            max_value=metric.max_value,
        )
    for checkin in spec.checkins:
        for question in checkin.questions:
            if question.min is not None and question.max is not None:
                bounds[(ConditionSource.ANSWER, question.id)] = ValueBound(
                    min_value=float(question.min),
                    max_value=float(question.max),
                )
    return bounds


def _build_required_keys(spec: ProtocolSpec) -> tuple[tuple[ConditionSource, str], ...]:
    if not spec.checkins:
        return ()
    return tuple(
        (ConditionSource.ANSWER, question.id)
        for question in spec.checkins[0].questions
        if question.required
    )


_POST_OP_TEMPS: tuple[float, ...] = (37.0, 36.9, 36.8, 36.7, 36.6, 36.7, 36.6, 36.8, 37.0)
_POST_OP_PAINS: tuple[int, ...] = (3, 3, 2, 2, 2, 2, 2, 3, 3)

_HTN_102_SYS: tuple[int, ...] = (128, 126, 130, 129, 131, 127, 132, 133)
_HTN_102_DIA: tuple[int, ...] = (80, 79, 81, 80, 82, 79, 81, 82)
_HTN_102_PULSE: tuple[int, ...] = (70, 69, 72, 71, 74, 70, 75, 76)

_HTN_201_SYS: tuple[int, ...] = (129, 127, 125, 128, 126, 127, 125, 126, 128, 126)
_HTN_201_DIA: tuple[int, ...] = (81, 80, 79, 80, 78, 79, 78, 80, 79, 80)
_HTN_201_PULSE: tuple[int, ...] = (72, 70, 69, 71, 68, 70, 69, 72, 70, 71)

_ABX_TEMPS: tuple[float, ...] = (37.1, 37.0, 36.9, 36.8, 36.7, 36.9, 36.9)


def _synthetic_day_answers(
    protocol_slug: str,
    patient_tag: str,
    day_index: int,
    total_days: int,
) -> tuple[dict[str, object], dict[str, float]]:
    is_recent = day_index == total_days - 1
    if protocol_slug == "post_op_recovery":
        temp = 37.5 if is_recent else _POST_OP_TEMPS[day_index % len(_POST_OP_TEMPS)]
        pain = 4 if is_recent else _POST_OP_PAINS[day_index % len(_POST_OP_PAINS)]
        wound = "redness" if is_recent else "clean"
        feeling = "slightly_worse" if is_recent else "good"
        answers: dict[str, object] = {
            "pain_0_10": pain,
            "body_temp": temp,
            "wound_state": wound,
            "feeling": feeling,
        }
        metrics: dict[str, float] = {"body_temp": float(temp), "pain_0_10": float(pain)}
        return answers, metrics

    if protocol_slug == "hypertension_chronic":
        elevated = patient_tag == "102" and day_index in (total_days - 2, total_days - 1)
        if elevated:
            sys_bp, dia_bp, pulse = 164, 102, 86
        elif patient_tag == "102":
            sys_bp = _HTN_102_SYS[day_index % len(_HTN_102_SYS)]
            dia_bp = _HTN_102_DIA[day_index % len(_HTN_102_DIA)]
            pulse = _HTN_102_PULSE[day_index % len(_HTN_102_PULSE)]
        else:
            sys_bp = _HTN_201_SYS[day_index % len(_HTN_201_SYS)]
            dia_bp = _HTN_201_DIA[day_index % len(_HTN_201_DIA)]
            pulse = _HTN_201_PULSE[day_index % len(_HTN_201_PULSE)]
        headache = "mild" if elevated else "none"
        answers = {
            "systolic_bp": sys_bp,
            "diastolic_bp": dia_bp,
            "pulse": pulse,
            "chest_pain_or_neuro": False,
            "headache_or_dizziness": headache,
        }
        metrics = {
            "systolic_bp": float(sys_bp),
            "diastolic_bp": float(dia_bp),
            "pulse": float(pulse),
        }
        return answers, metrics

    urgent_day = patient_tag == "103" and day_index == total_days - 2
    temp = 39.1 if urgent_day else _ABX_TEMPS[day_index % len(_ABX_TEMPS)]
    rash = "widespread" if urgent_day else "none"
    gi_val = "mild_nausea" if day_index == 2 else "good"
    answers = {
        "body_temp": temp,
        "allergy_edema_or_breathing": False,
        "skin_rash": rash,
        "gi_tolerance": gi_val,
    }
    metrics = {"body_temp": float(temp)}
    return answers, metrics


async def _ensure_doctors(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    passcode: str,
) -> tuple[dict[str, DoctorId], int, int]:
    doctor_ids: dict[str, DoctorId] = {}
    created = 0
    skipped = 0
    for email, name, llm_enabled in _DEMO_DOCTORS:
        async with uow_factory() as uow:
            existing_id = await uow.session.scalar(select(Doctor.id).where(Doctor.email == email))
        if existing_id is not None:
            doctor_ids[email] = DoctorId(existing_id)
            skipped += 1
            continue

        profile = await create_doctor(
            uow_factory,
            clock,
            name=name,
            email=email,
            password=passcode,
        )
        if llm_enabled:
            async with uow_factory() as uow:
                await uow.session.execute(
                    update(Doctor).where(Doctor.id == profile.id).values(llm_enabled=True)
                )
                await uow.commit()
        doctor_ids[email] = profile.id
        created += 1
    return doctor_ids, created, skipped


def _load_protocol_specs_sync(protocols_dir: Path) -> dict[str, ProtocolSpec]:
    specs: dict[str, ProtocolSpec] = {}
    for yaml_path in sorted(protocols_dir.glob("*.yaml")):
        spec = load_protocol_file(yaml_path)
        specs[spec.slug] = spec
    return specs


async def _load_protocol_catalog(
    uow_factory: UnitOfWorkFactory,
    protocols_dir: Path,
) -> tuple[dict[str, ProtocolSpec], dict[str, ProtocolTemplateId]]:
    specs = await asyncio.to_thread(_load_protocol_specs_sync, protocols_dir)

    template_ids: dict[str, ProtocolTemplateId] = {}
    async with uow_factory() as uow:
        rows = (
            await uow.session.execute(
                select(ProtocolTemplate.slug, ProtocolTemplate.id).where(
                    ProtocolTemplate.is_system.is_(True)
                )
            )
        ).all()
        for slug, tpl_id in rows:
            template_ids[str(slug)] = ProtocolTemplateId(tpl_id)
    return specs, template_ids


async def _seed_active_patient(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    blueprint: _ActivePatientBlueprint,
    doctor_id: DoctorId,
    spec: ProtocolSpec,
    template_id: ProtocolTemplateId,
) -> bool:
    async with uow_factory() as uow:
        exists_id = await uow.session.scalar(
            select(Patient.id).where(
                Patient.doctor_id == doctor_id,
                Patient.display_name == blueprint.display_name,
            )
        )
    if exists_id is not None:
        return False

    now = clock.now()
    history_start = (now - timedelta(days=blueprint.history_days)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    patient_id = PatientId(uuid4())
    pseudo_id = uuid4()

    async with uow_factory() as uow:
        uow.session.add(
            Patient(
                id=patient_id,
                doctor_id=doctor_id,
                pseudo_id=pseudo_id,
                display_name=blueprint.display_name,
                telegram_user_id=blueprint.telegram_user_id,
                timezone=spec.default_timezone,
                status="active",
                quiet_hours={"start": "22:00", "end": "08:00"},
                locale="ru",
                show_medication_names=False,
                created_at=history_start - timedelta(hours=2),
            )
        )
        await uow.flush()
        for scope in ("reminders", "doctor_sharing"):
            uow.session.add(
                Consent(
                    id=uuid4(),
                    patient_id=patient_id,
                    version="1.0",
                    scope=scope,
                    given_at=history_start - timedelta(hours=1),
                    withdrawn_at=None,
                )
            )
        await uow.commit()

    plan_result = await create_plan_version(
        uow_factory,
        clock,
        CreatePlanVersionCommand(
            doctor_id=doctor_id,
            patient_id=patient_id,
            spec=spec,
            template_id=template_id,
            change_note=blueprint.plan_change_note,
        ),
    )
    plan_ver_id: PlanVersionId = plan_result.plan_version_id

    async with uow_factory() as uow:
        item_rows = (
            await uow.session.scalars(
                select(PlanItem).where(PlanItem.plan_version_id == plan_ver_id)
            )
        ).all()
        checkin_rows = (
            await uow.session.scalars(
                select(CheckinDef).where(CheckinDef.plan_version_id == plan_ver_id)
            )
        ).all()
        metric_rows = (
            await uow.session.scalars(
                select(MetricDef).where(MetricDef.plan_version_id == plan_ver_id)
            )
        ).all()

        items_by_title: dict[str, PlanItem] = {row.title: row for row in item_rows}
        metric_by_key: dict[str, MetricDef] = {row.key: row for row in metric_rows}
        primary_checkin: CheckinDef | None = checkin_rows[0] if checkin_rows else None

        occ_index = 0
        seen_item_due: set[tuple[UUID, datetime]] = set()
        for item_idx, item_spec in enumerate(spec.plan_items, start=1):
            db_item = items_by_title.get(item_spec.title)
            if db_item is None:
                continue
            item_key = item_spec.key or f"item_{item_idx}"
            past_materialized = materialize_occurrences(
                schedule=item_spec.schedule,
                window_minutes=item_spec.window_minutes,
                timezone_name=spec.default_timezone,
                now=history_start,
                horizon_days=blueprint.history_days,
                item_key=item_key,
                plan_item_id=PlanItemId(db_item.id),
                plan_version_id=plan_ver_id,
            )
            cutoff = now - timedelta(hours=2)
            for occ in past_materialized:
                if occ.due_at >= cutoff:
                    continue
                pair = (db_item.id, occ.due_at)
                if pair in seen_item_due:
                    continue
                seen_item_due.add(pair)

                action = blueprint.action_cycle[occ_index % len(blueprint.action_cycle)]
                send_delay = 4 + (occ_index % 12)
                first_sent = occ.due_at + timedelta(seconds=send_delay)
                if action == "taken":
                    close_offset_min = min(item_spec.window_minutes - 5, 10 + (occ_index % 25))
                    closed_at = occ.due_at + timedelta(minutes=max(5, close_offset_min))
                elif action == "skipped":
                    closed_at = occ.due_at + timedelta(minutes=20)
                else:
                    closed_at = occ.window_end

                occ_uuid = uuid4()
                uow.session.add(
                    ReminderOccurrence(
                        id=occ_uuid,
                        plan_item_id=db_item.id,
                        patient_id=patient_id,
                        due_at=occ.due_at,
                        next_send_at=occ.next_send_at,
                        window_end=occ.window_end,
                        status=action,
                        attempt=1,
                        snooze_count=0,
                        first_sent_at=first_sent,
                        closed_at=closed_at,
                    )
                )
                await uow.flush()
                uow.session.add(
                    AdherenceEvent(
                        id=uuid4(),
                        occurrence_id=occ_uuid,
                        patient_id=patient_id,
                        action=action,
                        idempotency_key=f"seed:{blueprint.tag}:{occ_uuid.hex[:16]}:{action}",
                        source="simulator",
                        at=closed_at,
                    )
                )
                occ_index += 1

            # Будущие scheduled-слоты для синтетических пациентов (telegram_user_id 910001..920001)
            # намеренно не создаются, чтобы фоновый обработчик с реальным TELEGRAM_BOT_TOKEN
            # не отправлял реальные запросы
            # на фиктивные chat_id (TG_400 / delivery_dead).

        bounds = _build_triage_bounds(spec)
        required_keys = _build_required_keys(spec)
        last_triage_id: UUID | None = None
        for day_idx in range(blueprint.history_days):
            day_ts = history_start + timedelta(days=day_idx, hours=16)
            if day_ts >= now:
                continue
            answers, metric_values = _synthetic_day_answers(
                blueprint.protocol_slug,
                blueprint.tag,
                day_idx,
                blueprint.history_days,
            )
            if primary_checkin is not None:
                uow.session.add(
                    CheckinResponse(
                        id=uuid4(),
                        patient_id=patient_id,
                        checkin_def_id=primary_checkin.id,
                        answers=answers,
                        submitted_at=day_ts,
                    )
                )
            for metric_key, metric_val in metric_values.items():
                mdef = metric_by_key.get(metric_key)
                if mdef is not None:
                    uow.session.add(
                        MetricEntry(
                            id=uuid4(),
                            patient_id=patient_id,
                            metric_def_id=mdef.id,
                            metric_key=metric_key,
                            value=metric_val,
                            measured_at=day_ts,
                            source="simulator",
                        )
                    )
            triage_res = evaluate_triage(
                spec.triage_rules,
                TriageInputs(answers=answers, metrics=metric_values),
                required_keys=required_keys,
                value_bounds=bounds,
                default_level=spec.triage_default_level,
            )
            triage_uuid = uuid4()
            last_triage_id = triage_uuid
            uow.session.add(
                TriageSession(
                    id=triage_uuid,
                    patient_id=patient_id,
                    plan_version_id=plan_ver_id,
                    trigger="checkin",
                    inputs={"answers": answers, "metrics": metric_values},
                    level=triage_res.level.value,
                    rule_ids=list(triage_res.matched_rule_codes),
                    reason=triage_res.reason,
                    message_key=triage_res.message_key,
                    created_at=day_ts + timedelta(seconds=2),
                )
            )
        await uow.flush()

        closed_created = now - timedelta(
            hours=blueprint.closed_age_hours,
            minutes=blueprint.closed_age_minutes,
        )
        closed_first_resp = closed_created + timedelta(minutes=blueprint.closed_response_minutes)
        closed_cons_id = uuid4()
        uow.session.add(
            Consultation(
                id=closed_cons_id,
                patient_id=patient_id,
                doctor_id=doctor_id,
                status="closed",
                source="triage",
                triage_session_id=last_triage_id,
                outcome=blueprint.closed_outcome,
                first_response_at=closed_first_resp,
                sla_deadline_at=closed_created + timedelta(hours=4),
                created_at=closed_created,
                closed_at=closed_first_resp + timedelta(minutes=10),
            )
        )
        await uow.flush()
        uow.session.add(
            ConsultationMessage(
                id=uuid4(),
                consultation_id=closed_cons_id,
                author="patient",
                body=blueprint.closed_patient_msg,
                created_at=closed_created,
            )
        )
        uow.session.add(
            ConsultationMessage(
                id=uuid4(),
                consultation_id=closed_cons_id,
                author="doctor",
                body=blueprint.closed_doctor_msg,
                created_at=closed_first_resp,
            )
        )

        if blueprint.has_open_consultation:
            open_created = now - timedelta(minutes=40)
            open_cons_id = uuid4()
            uow.session.add(
                Consultation(
                    id=open_cons_id,
                    patient_id=patient_id,
                    doctor_id=doctor_id,
                    status="queued",
                    source="triage",
                    triage_session_id=last_triage_id,
                    outcome=None,
                    first_response_at=None,
                    sla_deadline_at=open_created + timedelta(hours=4),
                    created_at=open_created,
                    closed_at=None,
                )
            )
            await uow.flush()
            uow.session.add(
                ConsultationMessage(
                    id=uuid4(),
                    consultation_id=open_cons_id,
                    author="patient",
                    body=blueprint.open_patient_msg,
                    created_at=open_created,
                )
            )

        if (
            blueprint.escalation_reason is not None
            and blueprint.escalation_status is not None
            and blueprint.escalation_dedup_key is not None
        ):
            existing_esc = await uow.session.scalar(
                select(Escalation.id).where(Escalation.dedup_key == blueprint.escalation_dedup_key)
            )
            if existing_esc is None:
                esc_created = now - timedelta(hours=3)
                esc_level = (
                    "urgent" if blueprint.escalation_reason == "red_flag" else "contact_doctor"
                )
                esc_context: dict[str, object] = (
                    {"consecutive_misses": 3, "threshold": 3}
                    if blueprint.escalation_reason == "miss_streak"
                    else {
                        "trigger": "checkin",
                        "symptom": "Сыпь на предплечьях, температура 39,1 °C",
                    }
                )
                uow.session.add(
                    Escalation(
                        id=uuid4(),
                        patient_id=patient_id,
                        doctor_id=doctor_id,
                        reason=blueprint.escalation_reason,
                        level=esc_level,
                        context=esc_context,
                        status=blueprint.escalation_status,
                        dedup_key=blueprint.escalation_dedup_key,
                        created_at=esc_created,
                        acked_at=(
                            esc_created + timedelta(minutes=12)
                            if blueprint.escalation_status == "ack"
                            else None
                        ),
                        closed_at=None,
                    )
                )

        await uow.commit()
    return True


async def _seed_invited_patient(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    doctor_id: DoctorId,
    spec: ProtocolSpec,
    template_id: ProtocolTemplateId,
    bot_username: str,
) -> bool:
    async with uow_factory() as uow:
        exists_id = await uow.session.scalar(
            select(Patient.id).where(
                Patient.doctor_id == doctor_id,
                Patient.display_name == _INVITED_PATIENT_NAME,
            )
        )
    if exists_id is not None:
        return False

    invited = await create_patient_and_invite(
        uow_factory,
        clock,
        doctor_id=doctor_id,
        display_name=_INVITED_PATIENT_NAME,
        timezone=spec.default_timezone,
        bot_username=bot_username,
    )
    await create_plan_version(
        uow_factory,
        clock,
        CreatePlanVersionCommand(
            doctor_id=doctor_id,
            patient_id=invited.patient_id,
            spec=spec,
            template_id=template_id,
            change_note="Первичный послеоперационный план, приглашение в бот отправлено пациенту.",
        ),
    )
    return True


async def seed_demo_data(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    database_name: str,
    protocols_dir: Path,
    doctor_passcode: str,
    bot_username: str = "",
) -> SeedSummary:
    proto_res = await import_system_protocols(uow_factory, clock, protocols_dir=protocols_dir)
    specs, template_ids = await _load_protocol_catalog(uow_factory, protocols_dir)
    doctor_ids, doctors_created, doctors_skipped = await _ensure_doctors(
        uow_factory, clock, doctor_passcode
    )

    patients_created = 0
    patients_skipped = 0
    for blueprint in _ACTIVE_PATIENTS:
        spec = specs[blueprint.protocol_slug]
        template_id = template_ids[blueprint.protocol_slug]
        created = await _seed_active_patient(
            uow_factory,
            clock,
            blueprint,
            doctor_ids[blueprint.doctor_email],
            spec,
            template_id,
        )
        if created:
            patients_created += 1
        else:
            patients_skipped += 1

    invited_created = await _seed_invited_patient(
        uow_factory,
        clock,
        doctor_ids[_INVITED_PATIENT_DOCTOR_EMAIL],
        specs[_INVITED_PATIENT_PROTOCOL],
        template_ids[_INVITED_PATIENT_PROTOCOL],
        bot_username=bot_username,
    )
    if invited_created:
        patients_created += 1
    else:
        patients_skipped += 1

    return SeedSummary(
        database_name=database_name,
        protocols_loaded=proto_res.loaded,
        protocols_inserted=proto_res.inserted,
        doctors_created=doctors_created,
        doctors_skipped=doctors_skipped,
        patients_created=patients_created,
        patients_skipped=patients_skipped,
    )


async def _run_seed(
    *,
    database_url: str,
    database_name: str,
    protocols_dir: Path,
    doctor_passcode: str,
    bot_username: str,
) -> SeedSummary:
    engine = create_engine(database_url)
    try:
        uow_factory = UnitOfWorkFactory(create_session_factory(engine))
        return await seed_demo_data(
            uow_factory,
            SystemClock(),
            database_name=database_name,
            protocols_dir=protocols_dir,
            doctor_passcode=doctor_passcode,
            bot_username=bot_username,
        )
    finally:
        await engine.dispose()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Идемпотентное наполнение демонстрационной БД синтетическими данными."
    )
    parser.add_argument(
        "--protocols-dir",
        type=Path,
        default=DEFAULT_PROTOCOLS_DIR,
        help="Каталог шаблонов протоколов YAML.",
    )
    parser.add_argument(
        "--allow-non-demo",
        action="store_true",
        help="Разрешить нестандартное имя БД вне prod (не отменяет запрет APP_ENV=prod).",
    )
    parser.add_argument(
        "--doctor-password",
        type=str,
        default=None,
        help="Пароль для создаваемых демонстрационных врачей (8..128 символов).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Проверить защитные условия без подключения к PostgreSQL.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return code

    raw_app_env = os.environ.get("APP_ENV", "")
    if raw_app_env.strip().lower() == "prod":
        sys.stderr.write("ERROR: заполнение БД при APP_ENV=prod запрещено.\n")
        return 2
    if raw_app_env.strip() and raw_app_env.strip().lower() not in ALLOWED_APP_ENVS:
        sys.stderr.write(
            f"ERROR: неподдерживаемое значение APP_ENV={raw_app_env.strip()!r}; "
            "допустимы dev, test или demo.\n"
        )
        return 2

    try:
        settings = Settings()
        db_name = guard_demo_environment(
            app_env=settings.app_env,
            allow_demo_seed=settings.allow_demo_seed,
            database_url=settings.database_url,
            allow_non_demo=bool(args.allow_non_demo),
        )
        doctor_passcode = _resolve_doctor_passcode(args.doctor_password)
    except (SeedGuardError, PydanticValidationError, ValueError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2

    protocols_dir: Path = args.protocols_dir
    if args.dry_run:
        sys.stdout.write(
            f"OK: защита пройдена, целевая БД={db_name}, APP_ENV={settings.app_env} "
            "(dry-run, без подключения к БД).\n"
        )
        return 0

    if not protocols_dir.is_dir():
        sys.stderr.write(f"ERROR: каталог протоколов не найден: {protocols_dir}\n")
        return 2

    try:
        summary = asyncio.run(
            _run_seed(
                database_url=settings.database_url,
                database_name=db_name,
                protocols_dir=protocols_dir,
                doctor_passcode=doctor_passcode,
                bot_username=settings.telegram_bot_username,
            )
        )
    except SQLAlchemyError as exc:
        sys.stderr.write(
            f"ERROR: ошибка подключения или запроса к базе данных ({type(exc).__name__}).\n"
        )
        return 2
    except (DomainError, SeedGuardError, OSError, KeyError) as exc:
        sys.stderr.write(
            f"ERROR: не удалось выполнить заполнение демонстрационными данными: {exc}\n"
        )
        return 2

    sys.stdout.write(
        "Демо-данные синхронизированы "
        f"(БД={summary.database_name}): "
        f"протоколы={summary.protocols_loaded} (добавлено {summary.protocols_inserted}), "
        f"врачи +{summary.doctors_created} / пропущено {summary.doctors_skipped}, "
        f"пациенты +{summary.patients_created} / пропущено {summary.patients_skipped}.\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
