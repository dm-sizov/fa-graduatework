"""Офлайн-симуляция сопровождения пациентов и расчёт модели очереди M/M/c (Эрланг C)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import io
import math
import os
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time as wall_time, timedelta
from pathlib import Path
from typing import Literal, TypeVar
from uuid import UUID

from application.ports.channel import OutboundMessage, RateLimitError, TemporaryDeliveryError
from domain.errors import DomainError
from domain.escalation import ClosedOccurrenceRecord, evaluate_adherence_escalation
from domain.ids import OccurrenceId, PatientId, PlanItemId
from domain.metrics import (
    DeliveryLatencySample,
    ErlangCResult,
    OverviewMetrics,
    QueueingComparison,
    ResponseTimeSample,
    calculate_erlang_c,
    calculate_overview_metrics,
    compare_remote_deflection,
)
from domain.protocol import ConditionSource, ProtocolSpec, TriageLevel
from domain.schedule import QuietHours, materialize_occurrences
from domain.triage import TriageInputs, ValueBound, detect_red_flags, evaluate_triage
from infrastructure.clock import MutableClock
from infrastructure.protocol_files import load_protocol_file
from infrastructure.telegram.fake import FakeChannelAdapter

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
DEFAULT_PROTOCOLS_DIR: Path = REPO_ROOT / "protocols"
DEFAULT_OUTPUT_DIR: Path = REPO_ROOT / "reports"
SIMULATION_START: datetime = datetime(2026, 3, 1, 0, 0, tzinfo=UTC)

_U64_MASK: int = (1 << 64) - 1
_T = TypeVar("_T")

CohortName = Literal[
    "high_adherence",
    "moderate_adherence",
    "low_adherence",
    "high_risk_symptoms",
]

COHORT_ORDER: tuple[CohortName, ...] = (
    "high_adherence",
    "moderate_adherence",
    "low_adherence",
    "high_risk_symptoms",
)

COHORT_LABELS_RU: dict[CohortName, str] = {
    "high_adherence": "Высокая приверженность",
    "moderate_adherence": "Умеренная приверженность",
    "low_adherence": "Низкая приверженность",
    "high_risk_symptoms": "Повышенный риск симптомов",
}

SENSITIVITY_DEFLECTION_LEVELS: tuple[float, ...] = (0.10, 0.20, 0.30)
REMOTE_CONSULTATION_OVERHEAD_MIN: float = 3.0
ESCALATION_OVERHEAD_MIN: float = 2.0


@dataclass(frozen=True, slots=True)
class AdjustedQueueingEstimate:
    """Оценка эффекта M/M/c с поправкой μ_eff на дистанционную нагрузку врача."""

    consultation_overhead_min: float
    escalation_overhead_min: float
    remote_cons_per_hour: float
    remote_esc_per_hour: float
    overhead_min_per_doctor_hour: float
    effective_service_rate: float | None
    after: ErlangCResult | None
    w_q_reduction_pct: float | None


class SplitMix64:
    """Компактный детерминированный ГПСЧ SplitMix64 без модуля random."""

    def __init__(self, seed: int) -> None:
        self._state: int = seed & _U64_MASK

    def next_u64(self) -> int:
        self._state = (self._state + 0x9E3779B97F4A7C15) & _U64_MASK
        z = self._state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _U64_MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _U64_MASK
        return (z ^ (z >> 31)) & _U64_MASK

    def uniform(self, low: float = 0.0, high: float = 1.0) -> float:
        unit = (self.next_u64() >> 11) / float(1 << 53)
        return low + (high - low) * unit

    def randint(self, low: int, high: int) -> int:
        span = high - low + 1
        return low + (self.next_u64() % span)

    def chance(self, probability: float) -> bool:
        return self.uniform() < probability

    def weighted_choice(self, items: Sequence[tuple[_T, float]]) -> _T:
        total = math.fsum(weight for _, weight in items)
        threshold = self.uniform(0.0, total)
        acc = 0.0
        for value, weight in items:
            acc += weight
            if threshold <= acc:
                return value
        return items[-1][0]

    def next_uuid(self) -> UUID:
        hi = self.next_u64()
        lo = self.next_u64()
        raw = ((hi << 64) | lo) & ((1 << 128) - 1)
        return UUID(int=raw)


@dataclass(frozen=True, slots=True)
class _CohortProfile:
    name: CohortName
    taken_prob: float
    skipped_prob: float
    missed_prob: float
    watch_prob: float
    contact_prob: float
    urgent_prob: float
    free_text_rf_prob: float


_COHORT_PROFILES: dict[CohortName, _CohortProfile] = {
    "high_adherence": _CohortProfile(
        name="high_adherence",
        taken_prob=0.91,
        skipped_prob=0.04,
        missed_prob=0.05,
        watch_prob=0.08,
        contact_prob=0.02,
        urgent_prob=0.004,
        free_text_rf_prob=0.002,
    ),
    "moderate_adherence": _CohortProfile(
        name="moderate_adherence",
        taken_prob=0.79,
        skipped_prob=0.09,
        missed_prob=0.12,
        watch_prob=0.14,
        contact_prob=0.05,
        urgent_prob=0.008,
        free_text_rf_prob=0.004,
    ),
    "low_adherence": _CohortProfile(
        name="low_adherence",
        taken_prob=0.54,
        skipped_prob=0.16,
        missed_prob=0.30,
        watch_prob=0.18,
        contact_prob=0.09,
        urgent_prob=0.015,
        free_text_rf_prob=0.008,
    ),
    "high_risk_symptoms": _CohortProfile(
        name="high_risk_symptoms",
        taken_prob=0.75,
        skipped_prob=0.10,
        missed_prob=0.15,
        watch_prob=0.26,
        contact_prob=0.18,
        urgent_prob=0.06,
        free_text_rf_prob=0.03,
    ),
}


@dataclass(slots=True)
class _CohortCounters:
    patients: int = 0
    taken: int = 0
    skipped: int = 0
    missed: int = 0
    taken_on_time: int = 0
    triage_ok: int = 0
    triage_watch: int = 0
    triage_contact: int = 0
    triage_urgent: int = 0
    consultations_remote: int = 0
    consultations_plan_changed: int = 0
    consultations_visit_required: int = 0
    delivery_samples: list[DeliveryLatencySample] = field(default_factory=list)
    response_samples: list[ResponseTimeSample] = field(default_factory=list)


@dataclass(slots=True)
class _SimPatient:
    index: int
    patient_id: PatientId
    chat_id: int
    cohort: CohortName
    spec: ProtocolSpec
    quiet_hours: QuietHours | None
    item_ids: dict[str, PlanItemId]
    history: list[ClosedOccurrenceRecord]


@dataclass(frozen=True, slots=True)
class _ScheduledDispatch:
    patient_idx: int
    item_key: str
    item_idx: int
    due_at: datetime
    next_send_at: datetime
    window_end: datetime
    dedup_key: str
    shifted_by_quiet_hours: bool


@dataclass(frozen=True, slots=True)
class SimulationConfig:
    days: int
    patients: int
    seed: int
    protocols_dir: Path
    output_dir: Path
    queue_servers: int
    queue_service_rate: float
    queue_arrival_rate: float
    excess_visit_share: float


@dataclass(frozen=True, slots=True)
class SimulationResult:
    config: SimulationConfig
    total_reminders: int
    delivered_reminders: int
    lost_reminders: int
    duplicate_deliveries: int
    blocked_duplicate_dispatches: int
    retried_deliveries: int
    duplicate_adherence_events: int
    blocked_duplicate_callbacks: int
    quiet_hours_shifted: int
    overall_metrics: OverviewMetrics
    consultation_remote_rate: float
    symptomatic_remote_rate: float
    cohort_counts: dict[CohortName, int]
    cohort_metrics: dict[CohortName, OverviewMetrics]
    triage_counts: dict[str, int]
    escalations_by_reason: dict[str, int]
    consultations_by_outcome: dict[str, int]
    avg_time_to_escalation_sec: float | None
    base_queueing: QueueingComparison
    adjusted_queueing: AdjustedQueueingEstimate
    sensitivity_queueing: tuple[QueueingComparison, ...]
    gate_failures: tuple[str, ...]


_COHORT_WEIGHTS: tuple[int, ...] = (40, 35, 15, 10)


def _assign_cohorts(patient_count: int) -> list[CohortName]:
    """Распределяет синтетических пациентов по 4 когортам методом наибольших остатков."""
    if patient_count <= 0:
        return []
    quotas = [divmod(patient_count * weight, 100) for weight in _COHORT_WEIGHTS]
    counts = [q for q, _ in quotas]
    remaining = patient_count - sum(counts)
    remainder_order = sorted(
        range(len(_COHORT_WEIGHTS)),
        key=lambda idx: (-quotas[idx][1], idx),
    )
    for idx in remainder_order[:remaining]:
        counts[idx] += 1

    result: list[CohortName] = []
    for cohort, count in zip(COHORT_ORDER, counts, strict=True):
        result.extend([cohort] * count)
    return result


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


def _generate_checkin_payload(
    spec: ProtocolSpec,
    severity: Literal["ok", "watch", "contact_doctor", "urgent"],
    rng: SplitMix64,
) -> tuple[dict[str, object], dict[str, float]]:
    if spec.slug == "post_op_recovery":
        if severity == "urgent":
            temp = round(rng.uniform(38.6, 39.4), 1)
            pain = rng.randint(8, 9)
            wound = "bleeding" if rng.chance(0.5) else "clean"
            feeling = "much_worse"
        elif severity == "contact_doctor":
            temp = round(rng.uniform(37.9, 38.4), 1)
            pain = rng.randint(6, 7)
            wound = "redness"
            feeling = "much_worse" if rng.chance(0.4) else "slightly_worse"
        elif severity == "watch":
            temp = round(rng.uniform(37.3, 37.7), 1)
            pain = rng.randint(4, 5)
            wound = "redness" if rng.chance(0.5) else "clean"
            feeling = "slightly_worse"
        else:
            temp = round(rng.uniform(36.4, 37.1), 1)
            pain = rng.randint(0, 3)
            wound = "clean"
            feeling = "good"
        answers: dict[str, object] = {
            "pain_0_10": pain,
            "body_temp": temp,
            "wound_state": wound,
            "feeling": feeling,
        }
        return answers, {"body_temp": float(temp), "pain_0_10": float(pain)}

    if spec.slug == "hypertension_chronic":
        if severity == "urgent":
            sys_bp = rng.randint(182, 198)
            dia_bp = rng.randint(115, 126)
            pulse = rng.randint(96, 118)
            chest_neuro = rng.chance(0.35)
            headache = "severe"
        elif severity == "contact_doctor":
            sys_bp = rng.randint(162, 176)
            dia_bp = rng.randint(100, 112)
            pulse = rng.randint(88, 108)
            chest_neuro = False
            headache = "severe" if rng.chance(0.4) else "mild"
        elif severity == "watch":
            sys_bp = rng.randint(142, 156)
            dia_bp = rng.randint(90, 98)
            pulse = rng.randint(82, 106)
            chest_neuro = False
            headache = "mild"
        else:
            sys_bp = rng.randint(114, 134)
            dia_bp = rng.randint(72, 86)
            pulse = rng.randint(62, 84)
            chest_neuro = False
            headache = "none"
        answers = {
            "systolic_bp": sys_bp,
            "diastolic_bp": dia_bp,
            "pulse": pulse,
            "chest_pain_or_neuro": chest_neuro,
            "headache_or_dizziness": headache,
        }
        return answers, {
            "systolic_bp": float(sys_bp),
            "diastolic_bp": float(dia_bp),
            "pulse": float(pulse),
        }

    if severity == "urgent":
        temp = round(rng.uniform(39.0, 39.8), 1)
        allergy = rng.chance(0.3)
        rash = "widespread" if rng.chance(0.6) else "none"
        gi = "mild_nausea"
    elif severity == "contact_doctor":
        temp = round(rng.uniform(38.1, 38.8), 1)
        allergy = False
        rash = "mild_local" if rng.chance(0.5) else "none"
        gi = "severe_diarrhea" if rash == "none" else "mild_nausea"
    elif severity == "watch":
        temp = round(rng.uniform(37.5, 37.9), 1)
        allergy = False
        rash = "none"
        gi = "mild_nausea"
    else:
        temp = round(rng.uniform(36.4, 37.2), 1)
        allergy = False
        rash = "none"
        gi = "good"
    answers = {
        "body_temp": temp,
        "allergy_edema_or_breathing": allergy,
        "skin_rash": rash,
        "gi_tolerance": gi,
    }
    return answers, {"body_temp": float(temp)}


def _load_protocols_sync(protocols_dir: Path) -> tuple[ProtocolSpec, ...]:
    yaml_files = sorted(protocols_dir.glob("*.yaml"))
    if not yaml_files:
        raise FileNotFoundError(f"No YAML protocol files found in {protocols_dir}.")
    return tuple(load_protocol_file(path) for path in yaml_files)


async def run_simulation(config: SimulationConfig) -> SimulationResult:
    protocols = await asyncio.to_thread(_load_protocols_sync, config.protocols_dir)
    rng = SplitMix64(config.seed)
    clock = MutableClock(SIMULATION_START)
    adapter = FakeChannelAdapter()

    bounds_by_slug = {spec.slug: _build_triage_bounds(spec) for spec in protocols}
    required_by_slug = {spec.slug: _build_required_keys(spec) for spec in protocols}

    assigned_cohorts = _assign_cohorts(config.patients)
    patients: list[_SimPatient] = []
    cohort_counters: dict[CohortName, _CohortCounters] = {
        cohort: _CohortCounters() for cohort in COHORT_ORDER
    }

    for idx in range(config.patients):
        spec = protocols[idx % len(protocols)]
        cohort = assigned_cohorts[idx]
        quiet = (
            QuietHours(start=wall_time(20, 30), end=wall_time(8, 30))
            if (idx // len(protocols)) % 3 == 0
            else None
        )
        item_ids: dict[str, PlanItemId] = {}
        for item_idx, item in enumerate(spec.plan_items, start=1):
            key = item.key or f"item_{item_idx}"
            item_ids[key] = PlanItemId(rng.next_uuid())
        patients.append(
            _SimPatient(
                index=idx,
                patient_id=PatientId(rng.next_uuid()),
                chat_id=900_000 + idx,
                cohort=cohort,
                spec=spec,
                quiet_hours=quiet,
                item_ids=item_ids,
                history=[],
            )
        )
        cohort_counters[cohort].patients += 1

    scheduled: list[_ScheduledDispatch] = []
    quiet_hours_shifted = 0
    for patient in patients:
        for item_idx, item in enumerate(patient.spec.plan_items):
            item_key = item.key or f"item_{item_idx + 1}"
            occurrences = materialize_occurrences(
                schedule=item.schedule,
                window_minutes=item.window_minutes,
                timezone_name=patient.spec.default_timezone,
                now=SIMULATION_START,
                horizon_days=config.days,
                item_key=item_key,
                plan_item_id=patient.item_ids[item_key],
                quiet_hours=patient.quiet_hours,
            )
            for occ in occurrences:
                if occ.shifted_by_quiet_hours:
                    quiet_hours_shifted += 1
                scheduled.append(
                    _ScheduledDispatch(
                        patient_idx=patient.index,
                        item_key=item_key,
                        item_idx=item_idx,
                        due_at=occ.due_at,
                        next_send_at=occ.next_send_at,
                        window_end=occ.window_end,
                        dedup_key=occ.dedup_key,
                        shifted_by_quiet_hours=occ.shifted_by_quiet_hours,
                    )
                )

    scheduled.sort(
        key=lambda ev: (ev.next_send_at, ev.patient_idx, ev.item_key, ev.due_at),
    )

    seen_outbox_keys: set[str] = set()
    delivered_outbox_keys: set[str] = set()
    seen_callback_keys: set[str] = set()
    seen_escalation_keys: set[str] = set()

    duplicate_deliveries = 0
    blocked_duplicate_dispatches = 0
    retried_deliveries = 0
    duplicate_adherence_events = 0
    blocked_duplicate_callbacks = 0

    triage_counts: dict[str, int] = {
        TriageLevel.OK.value: 0,
        TriageLevel.WATCH.value: 0,
        TriageLevel.CONTACT_DOCTOR.value: 0,
        TriageLevel.URGENT.value: 0,
    }
    escalations_by_reason: dict[str, int] = {
        "miss_streak": 0,
        "low_rate": 0,
        "red_flag": 0,
    }
    consultations_by_outcome: dict[str, int] = {
        "remote_resolved": 0,
        "plan_changed": 0,
        "visit_required": 0,
    }
    escalation_delays_sec: list[float] = []

    for ev in scheduled:
        patient = patients[ev.patient_idx]
        profile = _COHORT_PROFILES[patient.cohort]
        counters = cohort_counters[patient.cohort]
        item_spec = patient.spec.plan_items[ev.item_idx]

        outbox_key = f"rem:{patient.index}:{ev.dedup_key}"
        message = OutboundMessage(text=f"Напоминание: {item_spec.title}")

        async def _dispatch_once(
            key: str,
            chat_id: int,
            outbound: OutboundMessage,
            base_send_at: datetime,
        ) -> tuple[bool, datetime]:
            nonlocal duplicate_deliveries, blocked_duplicate_dispatches, retried_deliveries
            if key in seen_outbox_keys:
                blocked_duplicate_dispatches += 1
                return False, base_send_at
            seen_outbox_keys.add(key)

            send_delay_sec = rng.uniform(1.0, 12.0)
            inject_fault = rng.chance(0.02)
            if inject_fault:
                if rng.chance(0.5):
                    adapter.inject_rate_limit(retry_after_sec=rng.uniform(5.0, 12.0))
                else:
                    adapter.inject_server_error(status_code=502)

            delivered = False
            attempts = 0
            while not delivered and attempts < 3:
                attempts += 1
                try:
                    await adapter.send(chat_id=chat_id, message=outbound)
                    delivered = True
                except RateLimitError as exc:
                    retried_deliveries += 1
                    send_delay_sec += exc.retry_after_sec
                except TemporaryDeliveryError:
                    retried_deliveries += 1
                    send_delay_sec += rng.uniform(4.0, 10.0)

            if delivered:
                if key in delivered_outbox_keys:
                    duplicate_deliveries += 1
                else:
                    delivered_outbox_keys.add(key)
            return delivered, base_send_at + timedelta(seconds=send_delay_sec)

        dispatched, sent_at = await _dispatch_once(
            outbox_key, patient.chat_id, message, ev.next_send_at
        )
        if dispatched:
            if sent_at > clock.now():
                clock.set(sent_at)
            counters.delivery_samples.append(
                DeliveryLatencySample(due_at=ev.next_send_at, sent_at=sent_at)
            )

        if rng.chance(0.05):
            await _dispatch_once(outbox_key, patient.chat_id, message, ev.next_send_at)

        action: Literal["taken", "skipped", "missed"] = rng.weighted_choice(
            (
                ("taken", profile.taken_prob),
                ("skipped", profile.skipped_prob),
                ("missed", profile.missed_prob),
            )
        )
        if action == "taken":
            if rng.chance(0.08):
                closed_at = ev.window_end + timedelta(minutes=rng.randint(5, 25))
            else:
                max_offset_sec = max(60, int((ev.window_end - sent_at).total_seconds()) - 30)
                close_offset_sec = rng.randint(60, min(max_offset_sec, 2400))
                closed_at = sent_at + timedelta(seconds=close_offset_sec)
        elif action == "skipped":
            closed_at = min(ev.window_end, sent_at + timedelta(minutes=rng.randint(3, 25)))
        else:
            closed_at = ev.window_end

        cb_key = f"cb:{patient.index}:{ev.dedup_key}"
        if cb_key in seen_callback_keys:
            duplicate_adherence_events += 1
        else:
            seen_callback_keys.add(cb_key)
            if action == "taken":
                counters.taken += 1
                if closed_at <= ev.window_end:
                    counters.taken_on_time += 1
            elif action == "skipped":
                counters.skipped += 1
            else:
                counters.missed += 1

            patient.history.append(
                ClosedOccurrenceRecord(
                    occurrence_id=OccurrenceId(rng.next_uuid()),
                    plan_item_id=patient.item_ids[ev.item_key],
                    due_at=ev.due_at,
                    closed_at=closed_at,
                    status=action,
                )
            )

        if rng.chance(0.10):
            if cb_key in seen_callback_keys:
                blocked_duplicate_callbacks += 1
            else:
                duplicate_adherence_events += 1

        esc_eval = evaluate_adherence_escalation(
            patient_id=patient.patient_id,
            occurrences=patient.history,
            policy=item_spec.escalation_policy,
            now=closed_at,
        )
        for decision in esc_eval.escalations:
            if decision.dedup_key not in seen_escalation_keys:
                seen_escalation_keys.add(decision.dedup_key)
                reason_key = decision.reason.value
                escalations_by_reason[reason_key] = escalations_by_reason.get(reason_key, 0) + 1
                escalation_delays_sec.append(rng.uniform(15.0, 55.0))

    free_text_samples: dict[str, tuple[str, ...]] = {
        "post_op_recovery": ("сильное кровотечение из шва", "шов разошелся"),
        "hypertension_chronic": ("сильная боль в груди и одышка", "давление 190 и головокружение"),
        "antibiotic_course": ("отек горла и трудно дышать", "крапивница по всему телу"),
    }

    for day_idx in range(config.days):
        checkin_time = SIMULATION_START + timedelta(days=day_idx, hours=19)
        if checkin_time > clock.now():
            clock.set(checkin_time)
        for patient in patients:
            profile = _COHORT_PROFILES[patient.cohort]
            counters = cohort_counters[patient.cohort]
            ok_prob = max(
                0.05, 1.0 - profile.watch_prob - profile.contact_prob - profile.urgent_prob
            )
            severity: Literal["ok", "watch", "contact_doctor", "urgent"] = rng.weighted_choice(
                (
                    ("ok", ok_prob),
                    ("watch", profile.watch_prob),
                    ("contact_doctor", profile.contact_prob),
                    ("urgent", profile.urgent_prob),
                )
            )
            answers, metrics = _generate_checkin_payload(patient.spec, severity, rng)
            triage_res = evaluate_triage(
                patient.spec.triage_rules,
                TriageInputs(answers=answers, metrics=metrics),
                required_keys=required_by_slug[patient.spec.slug],
                value_bounds=bounds_by_slug[patient.spec.slug],
                default_level=patient.spec.triage_default_level,
            )
            final_level = triage_res.level

            if rng.chance(profile.free_text_rf_prob):
                phrases = free_text_samples.get(patient.spec.slug, ("боль в груди",))
                phrase = phrases[rng.randint(0, len(phrases) - 1)]
                rf_match = detect_red_flags(
                    phrase,
                    protocol_keywords=patient.spec.red_flag_keywords,
                )
                if rf_match.matched:
                    final_level = TriageLevel.URGENT

            triage_counts[final_level.value] = triage_counts.get(final_level.value, 0) + 1
            if final_level is TriageLevel.OK:
                counters.triage_ok += 1
            elif final_level is TriageLevel.WATCH:
                counters.triage_watch += 1
            elif final_level is TriageLevel.CONTACT_DOCTOR:
                counters.triage_contact += 1
                resp_min = rng.uniform(8.0, 42.0)
                counters.response_samples.append(
                    ResponseTimeSample(
                        created_at=checkin_time,
                        first_response_at=checkin_time + timedelta(minutes=resp_min),
                    )
                )
                outcome: Literal["remote_resolved", "plan_changed", "visit_required"] = (
                    rng.weighted_choice(
                        (
                            ("remote_resolved", 0.72),
                            ("plan_changed", 0.18),
                            ("visit_required", 0.10),
                        )
                    )
                )
                consultations_by_outcome[outcome] += 1
                if outcome == "remote_resolved":
                    counters.consultations_remote += 1
                elif outcome == "plan_changed":
                    counters.consultations_plan_changed += 1
                else:
                    counters.consultations_visit_required += 1
            else:
                counters.triage_urgent += 1
                rf_key = f"red_flag:{patient.index}:{day_idx}"
                if rf_key not in seen_escalation_keys:
                    seen_escalation_keys.add(rf_key)
                    escalations_by_reason["red_flag"] = escalations_by_reason.get("red_flag", 0) + 1
                    escalation_delays_sec.append(rng.uniform(2.0, 12.0))

    all_delivery: list[DeliveryLatencySample] = []
    all_responses: list[ResponseTimeSample] = []
    cohort_metrics: dict[CohortName, OverviewMetrics] = {}
    cohort_counts: dict[CohortName, int] = {}

    total_taken = total_skipped = total_missed = total_on_time = 0
    total_ok = total_watch = total_urgent = total_remote = total_cons_closed = 0

    for cohort in COHORT_ORDER:
        cnt = cohort_counters[cohort]
        cohort_counts[cohort] = cnt.patients
        cons_closed = (
            cnt.consultations_remote
            + cnt.consultations_plan_changed
            + cnt.consultations_visit_required
        )
        cohort_metrics[cohort] = calculate_overview_metrics(
            taken=cnt.taken,
            skipped=cnt.skipped,
            missed=cnt.missed,
            taken_on_time=cnt.taken_on_time,
            delivery_samples=cnt.delivery_samples,
            triage_ok=cnt.triage_ok,
            triage_watch=cnt.triage_watch,
            consultations_remote_resolved=cnt.consultations_remote,
            total_resolved_inquiries=(
                cnt.triage_ok + cnt.triage_watch + cnt.triage_urgent + cons_closed
            ),
            response_samples=cnt.response_samples,
        )
        all_delivery.extend(cnt.delivery_samples)
        all_responses.extend(cnt.response_samples)
        total_taken += cnt.taken
        total_skipped += cnt.skipped
        total_missed += cnt.missed
        total_on_time += cnt.taken_on_time
        total_ok += cnt.triage_ok
        total_watch += cnt.triage_watch
        total_urgent += cnt.triage_urgent
        total_remote += cnt.consultations_remote
        total_cons_closed += cons_closed

    overall_metrics = calculate_overview_metrics(
        taken=total_taken,
        skipped=total_skipped,
        missed=total_missed,
        taken_on_time=total_on_time,
        delivery_samples=all_delivery,
        triage_ok=total_ok,
        triage_watch=total_watch,
        consultations_remote_resolved=total_remote,
        total_resolved_inquiries=total_ok + total_watch + total_urgent + total_cons_closed,
        response_samples=all_responses,
    )

    consultation_remote_rate = (total_remote / total_cons_closed) if total_cons_closed > 0 else 0.0
    non_ok_events = total_watch + total_urgent + total_cons_closed
    symptomatic_remote_rate = (
        ((total_watch + total_remote) / non_ok_events) if non_ok_events > 0 else 0.0
    )
    base_deflection = min(1.0, max(0.0, config.excess_visit_share * consultation_remote_rate))
    base_queueing = compare_remote_deflection(
        arrival_rate=config.queue_arrival_rate,
        service_rate=config.queue_service_rate,
        servers=config.queue_servers,
        deflection_share=base_deflection,
    )
    total_escalations = sum(escalations_by_reason.values())
    remote_cons_per_hour = config.queue_arrival_rate * config.excess_visit_share
    esc_per_cons = (total_escalations / total_cons_closed) if total_cons_closed > 0 else 0.0
    remote_esc_per_hour = remote_cons_per_hour * esc_per_cons
    overhead_min_per_doctor_hour = (
        remote_cons_per_hour * REMOTE_CONSULTATION_OVERHEAD_MIN
        + remote_esc_per_hour * ESCALATION_OVERHEAD_MIN
    ) / config.queue_servers
    if overhead_min_per_doctor_hour < 60.0:
        eff_mu = config.queue_service_rate * (1.0 - overhead_min_per_doctor_hour / 60.0)
        adj_res = calculate_erlang_c(
            arrival_rate=base_queueing.after.arrival_rate,
            service_rate=eff_mu,
            servers=config.queue_servers,
        )
        effective_service_rate: float | None = eff_mu
        adjusted_after: ErlangCResult | None = adj_res
        adjusted_w_q_red: float | None = (
            (base_queueing.before.w_q - adj_res.w_q) / base_queueing.before.w_q
            if base_queueing.before.w_q is not None
            and base_queueing.before.w_q > 0.0
            and adj_res.w_q is not None
            else None
        )
    else:
        effective_service_rate = None
        adjusted_after = None
        adjusted_w_q_red = None
    adjusted_queueing = AdjustedQueueingEstimate(
        consultation_overhead_min=REMOTE_CONSULTATION_OVERHEAD_MIN,
        escalation_overhead_min=ESCALATION_OVERHEAD_MIN,
        remote_cons_per_hour=remote_cons_per_hour,
        remote_esc_per_hour=remote_esc_per_hour,
        overhead_min_per_doctor_hour=overhead_min_per_doctor_hour,
        effective_service_rate=effective_service_rate,
        after=adjusted_after,
        w_q_reduction_pct=adjusted_w_q_red,
    )
    sensitivity_queueing = tuple(
        compare_remote_deflection(
            arrival_rate=config.queue_arrival_rate,
            service_rate=config.queue_service_rate,
            servers=config.queue_servers,
            deflection_share=level,
        )
        for level in SENSITIVITY_DEFLECTION_LEVELS
    )

    total_reminders = len(scheduled)
    delivered_reminders = len(adapter.sent)
    lost_reminders = max(0, total_reminders - delivered_reminders)

    gate_failures: list[str] = []
    if lost_reminders != 0:
        gate_failures.append(f"lost_reminders={lost_reminders} (expected 0)")
    if duplicate_deliveries != 0:
        gate_failures.append(f"duplicate_deliveries={duplicate_deliveries} (expected 0)")
    if duplicate_adherence_events != 0:
        gate_failures.append(
            f"duplicate_adherence_events={duplicate_adherence_events} (expected 0)"
        )

    avg_esc_sec = (
        math.fsum(escalation_delays_sec) / len(escalation_delays_sec)
        if escalation_delays_sec
        else None
    )

    return SimulationResult(
        config=config,
        total_reminders=total_reminders,
        delivered_reminders=delivered_reminders,
        lost_reminders=lost_reminders,
        duplicate_deliveries=duplicate_deliveries,
        blocked_duplicate_dispatches=blocked_duplicate_dispatches,
        retried_deliveries=retried_deliveries,
        duplicate_adherence_events=duplicate_adherence_events,
        blocked_duplicate_callbacks=blocked_duplicate_callbacks,
        quiet_hours_shifted=quiet_hours_shifted,
        overall_metrics=overall_metrics,
        consultation_remote_rate=consultation_remote_rate,
        symptomatic_remote_rate=symptomatic_remote_rate,
        cohort_counts=cohort_counts,
        cohort_metrics=cohort_metrics,
        triage_counts=triage_counts,
        escalations_by_reason=escalations_by_reason,
        consultations_by_outcome=consultations_by_outcome,
        avg_time_to_escalation_sec=avg_esc_sec,
        base_queueing=base_queueing,
        adjusted_queueing=adjusted_queueing,
        sensitivity_queueing=sensitivity_queueing,
        gate_failures=tuple(gate_failures),
    )


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "н/д"
    return f"{value * 100.0:.2f}%"


def _fmt_num(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "н/д"
    return f"{value:.{digits}f}"


def _fmt_minutes_from_hours(hours: float | None) -> str:
    if hours is None:
        return "н/д"
    return f"{hours * 60.0:.2f}"


def _fmt_csv_float(value: float | None, digits: int = 6) -> str:
    if value is None:
        return ""
    return f"{value:.{digits}f}"


def format_markdown_report(res: SimulationResult) -> str:
    cfg = res.config
    om = res.overall_metrics
    bq = res.base_queueing
    aq = res.adjusted_queueing
    status = "Пройдено" if not res.gate_failures else "Не пройдено"
    p_wait_delta: float | None = (
        (bq.after.p_wait - bq.before.p_wait) * 100.0
        if bq.before.p_wait is not None and bq.after.p_wait is not None
        else None
    )
    p_wait_delta_str = f"{p_wait_delta:+.2f} п.п." if p_wait_delta is not None else "н/д"
    w_q_red_str = (
        f"снижение на {_fmt_pct(bq.w_q_reduction_pct)}"
        if bq.w_q_reduction_pct is not None
        else "н/д"
    )
    l_q_red_str = (
        f"снижение на {_fmt_num(bq.l_q_reduction_abs, 3)}"
        if bq.l_q_reduction_abs is not None
        else "н/д"
    )
    lambda_delta = bq.after.arrival_rate - bq.before.arrival_rate

    lines: list[str] = [
        "# Отчёт имитационного моделирования сопровождения и модели очереди M/M/c",
        "",
        "## 1. Параметры эксперимента",
        "",
        "| Параметр | Значение |",
        "| --- | --- |",
        f"| Статус контрольных проверок | **{status}** |",
        f"| Виртуальный горизонт (дней) | {cfg.days} |",
        f"| Синтетических пациентов | {cfg.patients} |",
        f"| Начальное зерно ГПСЧ (SplitMix64) | {cfg.seed} |",
        f"| Число врачей-каналов (c) | {cfg.queue_servers} |",
        f"| Интенсивность обслуживания (μ, визитов/час) | {cfg.queue_service_rate:.2f} |",
        f"| Исходный поток обращений (λ₀, визитов/час) | {cfg.queue_arrival_rate:.2f} |",
        f"| Оценочная доля избыточных обращений | {cfg.excess_visit_share * 100.0:.1f}% |",
        "",
        "### Априорные сценарные параметры моделирования",
        "",
        "Отчёт представляет сценарный расчёт на синтетической модели с явно заданными "
        "априорными допущениями, а не измерение на реальной поликлинике:",
        "",
        "| Сценарный параметр | Заданное значение | Назначение в модели |",
        "| --- | --- | --- |",
        "| Исходы консультаций (`remote_resolved` / `plan_changed` / `visit_required`) | "
        "0.72 / 0.18 / 0.10 | "
        "Синтетическое распределение исходов обращений уровня «Связь с врачом» |",
        "| Время первого ответа врача | `U(8, 42)` мин | "
        "Сценарная задержка ответа врача в консультации |",
        "| Базовая задержка доставки уведомления | `U(1, 12)` с | "
        "Сценарная задержка отправки (+2% сбоев 429/502, 5% дублей outbox, 10% дублей нажатий) |",
        f"| Доля избыточных очных обращений (`excess_visit_share`) | {cfg.excess_visit_share:.2f} "
        "| Верхняя граница доли очных визитов, потенциально переводимых "
        "в дистанционное сопровождение |",
        f"| Исходный поток `λ₀` и норматив `μ` | `λ₀` = {cfg.queue_arrival_rate:.1f}, "
        f"`μ` = {cfg.queue_service_rate:.1f} визитов/ч (`c` = {cfg.queue_servers}) "
        "| Расчёт по нормативу 15 мин на приём (Приказ Минздрава № 290н) |",
        f"| Поправка на дистанционную нагрузку врача (`μ_eff`) | "
        f"{aq.consultation_overhead_min:.0f} мин/консультация, "
        f"{aq.escalation_overhead_min:.0f} мин/эскалация | "
        "Оценка затрат времени врача на дистанционное сопровождение |",
        "",
        "## 2. Надёжность доставки и отметок",
        "",
        "| Показатель | Значение | Критерий |",
        "| --- | --- | --- |",
        f"| Материализовано напоминаний | {res.total_reminders} | > 0 |",
        f"| Доставлено напоминаний | {res.delivered_reminders} | = всего |",
        f"| Потеряно напоминаний | {res.lost_reminders} | 0 |",
        f"| Дублей доставки | {res.duplicate_deliveries} | 0 |",
        f"| Подавлено повторных отправок (дедупликация исходящих) | "
        f"{res.blocked_duplicate_dispatches} | справочно |",
        f"| Успешных повторов при сбоях 429/502 | {res.retried_deliveries} | справочно |",
        f"| Дублей событий приверженности | {res.duplicate_adherence_events} | 0 |",
        f"| Подавлено повторных нажатий (дедупликация нажатий) | "
        f"{res.blocked_duplicate_callbacks} | справочно |",
        f"| Переносов по тихим часам | {res.quiet_hours_shifted} | справочно |",
        "",
        "## 3. Сводные клинические и операционные метрики",
        "",
        "| Метрика | Значение |",
        "| --- | --- |",
        f"| Приверженность | {_fmt_pct(om.adherence_rate)} |",
        f"| Выполнение вовремя | {_fmt_pct(om.on_time_rate)} |",
        f"| Доставка за 60 с | {_fmt_pct(om.delivery_within_60s_rate)} |",
        f"| Доля дистанционного разрешения консультаций | "
        f"{_fmt_pct(res.consultation_remote_rate)} |",
        f"| Доля дистанционных исходов среди симптоматических обращений | "
        f"{_fmt_pct(res.symptomatic_remote_rate)} |",
        f"| Сводная доля дистанционных исходов | {_fmt_pct(om.remote_resolution_rate)} |",
        f"| Среднее время первого ответа врача (мин) | {_fmt_num(om.avg_first_response_min)} |",
        f"| Среднее время до эскалации (с) | {_fmt_num(res.avg_time_to_escalation_sec)} |",
        "",
        "### Разбивка по поведенческим когортам",
        "",
        "| Когорта | Пациентов | Приверженность | Вовремя | "
        "Доставка <= 60 с | Дистанционные исходы |",
        "| --- | --- | --- | --- | --- | --- |",
    ]

    for cohort in COHORT_ORDER:
        cm = res.cohort_metrics[cohort]
        lines.append(
            f"| {COHORT_LABELS_RU[cohort]} | {res.cohort_counts[cohort]} | "
            f"{_fmt_pct(cm.adherence_rate)} | {_fmt_pct(cm.on_time_rate)} | "
            f"{_fmt_pct(cm.delivery_within_60s_rate)} | {_fmt_pct(cm.remote_resolution_rate)} |"
        )

    lines.extend(
        [
            "",
            "### Распределение оценок состояния, консультаций и эскалаций",
            "",
            "| Категория | Исход / причина | Количество |",
            "| --- | --- | --- |",
            f"| Оценка состояния | Норма | {res.triage_counts.get('ok', 0)} |",
            f"| Оценка состояния | Наблюдение | {res.triage_counts.get('watch', 0)} |",
            f"| Оценка состояния | Связь с врачом | {res.triage_counts.get('contact_doctor', 0)} |",
            f"| Оценка состояния | Срочно | {res.triage_counts.get('urgent', 0)} |",
            f"| Консультации | Решено дистанционно | "
            f"{res.consultations_by_outcome.get('remote_resolved', 0)} |",
            f"| Консультации | План скорректирован | "
            f"{res.consultations_by_outcome.get('plan_changed', 0)} |",
            f"| Консультации | Требуется очный визит | "
            f"{res.consultations_by_outcome.get('visit_required', 0)} |",
            f"| Эскалации | Серия пропусков | {res.escalations_by_reason.get('miss_streak', 0)} |",
            f"| Эскалации | Низкая приверженность | "
            f"{res.escalations_by_reason.get('low_rate', 0)} |",
            f"| Эскалации | Тревожные симптомы | {res.escalations_by_reason.get('red_flag', 0)} |",
            "",
            "## 4. Оценка эффекта по модели очереди M/M/c (Эрланг C)",
            "",
            f"Базовая расчётная доля отводимых очных обращений: "
            f"**{bq.deflection_share * 100.0:.2f}%** "
            f"(произведение доли избыточных обращений {cfg.excess_visit_share * 100.0:.1f}% "
            f"на консервативную долю дистанционного разрешения консультаций "
            f"{_fmt_pct(res.consultation_remote_rate)}).",
            "",
            "> **Методическое примечание:** для расчёта модели M/M/c используется консервативная "
            "доля дистанционного разрешения консультаций (отношение дистанционно закрытых "
            "консультаций к их общему числу) вместо сводной доли дистанционных исходов, поскольку "
            "последняя включает рутинные опросы с уровнем «Норма», не порождающие очных обращений. "
            "Дополнительно приведена промежуточная оценка по всем симптоматическим обращениям "
            "(уровни «Наблюдение», «Связь с врачом» и «Срочно»).",
            "",
            "| Показатель модели M/M/c | До внедрения | После внедрения | Изменение |",
            "| --- | --- | --- | --- |",
            f"| Поток обращений λ (визитов/час) | {bq.before.arrival_rate:.3f} | "
            f"{bq.after.arrival_rate:.3f} | {lambda_delta:+.3f} |",
            f"| Коэффициент загрузки ρ | {bq.before.utilization:.4f} | "
            f"{bq.after.utilization:.4f} | {bq.utilization_delta:+.4f} |",
            f"| Вероятность ожидания P_wait | {_fmt_pct(bq.before.p_wait)} | "
            f"{_fmt_pct(bq.after.p_wait)} | {p_wait_delta_str} |",
            f"| Среднее время ожидания W_q (мин) | {_fmt_minutes_from_hours(bq.before.w_q)} | "
            f"{_fmt_minutes_from_hours(bq.after.w_q)} | {w_q_red_str} |",
            f"| Средняя длина очереди L_q (пациентов) | {_fmt_num(bq.before.l_q, 3)} | "
            f"{_fmt_num(bq.after.l_q, 3)} | {l_q_red_str} |",
            "",
            "### Поправка μ_eff на затраты времени врача на дистанционные консультации и эскалации",
            "",
            "Для проверки устойчивости вывода учитывается время врачей "
            "на дистанционное сопровождение: "
            f"{aq.consultation_overhead_min:.0f} мин на консультацию "
            f"({aq.remote_cons_per_hour:.2f} обращений/ч на {cfg.queue_servers} врачей) и "
            f"{aq.escalation_overhead_min:.0f} мин на эскалацию "
            f"({aq.remote_esc_per_hour:.2f} эскалаций/ч в пропорции из симуляции). "
            f"Суммарная дистанционная нагрузка составляет "
            f"{aq.overhead_min_per_doctor_hour:.2f} мин на врача в час, что снижает "
            f"эффективную очную интенсивность с {cfg.queue_service_rate:.2f} до "
            f"μ_eff = {_fmt_num(aq.effective_service_rate, 3)} визитов/ч:",
            "",
            "| Сценарий M/M/c | μ (визитов/ч) | λ (визитов/ч) | ρ | "
            "P_wait | W_q (мин) | Снижение W_q к исходному | L_q |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            f"| До внедрения | {bq.before.service_rate:.3f} | {bq.before.arrival_rate:.3f} | "
            f"{bq.before.utilization:.4f} | {_fmt_pct(bq.before.p_wait)} | "
            f"{_fmt_minutes_from_hours(bq.before.w_q)} | 0.00% | {_fmt_num(bq.before.l_q, 3)} |",
            f"| После внедрения (без поправки μ) | {bq.after.service_rate:.3f} | "
            f"{bq.after.arrival_rate:.3f} | {bq.after.utilization:.4f} | "
            f"{_fmt_pct(bq.after.p_wait)} | {_fmt_minutes_from_hours(bq.after.w_q)} | "
            f"{_fmt_pct(bq.w_q_reduction_pct)} | {_fmt_num(bq.after.l_q, 3)} |",
            f"| После внедрения (с поправкой μ_eff) | {_fmt_num(aq.effective_service_rate, 3)} | "
            f"{bq.after.arrival_rate:.3f} | "
            f"{_fmt_num(aq.after.utilization if aq.after is not None else None, 4)} | "
            f"{_fmt_pct(aq.after.p_wait if aq.after is not None else None)} | "
            f"{_fmt_minutes_from_hours(aq.after.w_q if aq.after is not None else None)} | "
            f"{_fmt_pct(aq.w_q_reduction_pct)} | "
            f"{_fmt_num(aq.after.l_q if aq.after is not None else None, 3)} |",
            "",
            "### Анализ чувствительности по доле отведения обращений",
            "",
            "| Доля отведения | λ после | ρ после | W_q после (мин) | Снижение W_q | L_q после |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )

    for comp in res.sensitivity_queueing:
        lines.append(
            f"| {comp.deflection_share * 100.0:.0f}% | {comp.after.arrival_rate:.3f} | "
            f"{comp.after.utilization:.4f} | {_fmt_minutes_from_hours(comp.after.w_q)} | "
            f"{_fmt_pct(comp.w_q_reduction_pct)} | {_fmt_num(comp.after.l_q, 3)} |"
        )

    lines.extend(
        [
            "",
            "> **Ограничение модели:** приведённые показатели получены на синтетической модели и "
            "расчётной системе массового обслуживания M/M/c (норматив приёма 15 минут, "
            "Приказ Минздрава № 290н). Оценка носит модельный характер и не заменяет "
            "клинических испытаний.",
            "",
        ]
    )
    return "\n".join(lines)


def format_csv_report(res: SimulationResult) -> str:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["record_type", "group", "metric", "value"])

    om = res.overall_metrics
    summary_rows: list[tuple[str, str, str, str]] = [
        ("summary", "overall", "days", str(res.config.days)),
        ("summary", "overall", "patients", str(res.config.patients)),
        ("summary", "overall", "seed", str(res.config.seed)),
        ("summary", "overall", "adherence_rate", _fmt_csv_float(om.adherence_rate, 6)),
        ("summary", "overall", "on_time_rate", _fmt_csv_float(om.on_time_rate, 6)),
        (
            "summary",
            "overall",
            "delivery_within_60s_rate",
            _fmt_csv_float(om.delivery_within_60s_rate, 6),
        ),
        (
            "summary",
            "overall",
            "consultation_remote_rate",
            f"{res.consultation_remote_rate:.6f}",
        ),
        (
            "summary",
            "overall",
            "symptomatic_remote_rate",
            f"{res.symptomatic_remote_rate:.6f}",
        ),
        (
            "summary",
            "overall",
            "remote_resolution_rate",
            _fmt_csv_float(om.remote_resolution_rate, 6),
        ),
        (
            "summary",
            "overall",
            "avg_first_response_min",
            _fmt_csv_float(om.avg_first_response_min, 4),
        ),
        (
            "summary",
            "overall",
            "avg_time_to_escalation_sec",
            _fmt_csv_float(res.avg_time_to_escalation_sec, 4),
        ),
        ("reliability", "overall", "total_reminders", str(res.total_reminders)),
        ("reliability", "overall", "delivered_reminders", str(res.delivered_reminders)),
        ("reliability", "overall", "lost_reminders", str(res.lost_reminders)),
        ("reliability", "overall", "duplicate_deliveries", str(res.duplicate_deliveries)),
        (
            "reliability",
            "overall",
            "blocked_duplicate_dispatches",
            str(res.blocked_duplicate_dispatches),
        ),
        ("reliability", "overall", "retried_deliveries", str(res.retried_deliveries)),
        (
            "reliability",
            "overall",
            "duplicate_adherence_events",
            str(res.duplicate_adherence_events),
        ),
        (
            "reliability",
            "overall",
            "blocked_duplicate_callbacks",
            str(res.blocked_duplicate_callbacks),
        ),
        ("reliability", "overall", "quiet_hours_shifted", str(res.quiet_hours_shifted)),
    ]
    for row in summary_rows:
        writer.writerow(row)

    for cohort in COHORT_ORDER:
        cm = res.cohort_metrics[cohort]
        writer.writerow(["cohort", cohort, "patients", str(res.cohort_counts[cohort])])
        writer.writerow(["cohort", cohort, "adherence_rate", _fmt_csv_float(cm.adherence_rate, 6)])
        writer.writerow(["cohort", cohort, "on_time_rate", _fmt_csv_float(cm.on_time_rate, 6)])
        writer.writerow(
            [
                "cohort",
                cohort,
                "delivery_within_60s_rate",
                _fmt_csv_float(cm.delivery_within_60s_rate, 6),
            ]
        )
        writer.writerow(
            [
                "cohort",
                cohort,
                "remote_resolution_rate",
                _fmt_csv_float(cm.remote_resolution_rate, 6),
            ]
        )

    for lvl in ("ok", "watch", "contact_doctor", "urgent"):
        writer.writerow(["triage", lvl, "count", str(res.triage_counts.get(lvl, 0))])

    for reason in ("miss_streak", "low_rate", "red_flag"):
        writer.writerow(
            ["escalation", reason, "count", str(res.escalations_by_reason.get(reason, 0))]
        )

    for outcome in ("remote_resolved", "plan_changed", "visit_required"):
        writer.writerow(
            ["consultation", outcome, "count", str(res.consultations_by_outcome.get(outcome, 0))]
        )

    def _emit_queue_rows(group: str, comp: QueueingComparison) -> None:
        p_wait_before_str = f"{comp.before.p_wait:.6f}" if comp.before.p_wait is not None else ""
        p_wait_after_str = f"{comp.after.p_wait:.6f}" if comp.after.p_wait is not None else ""
        w_q_before_str = f"{comp.before.w_q * 60.0:.4f}" if comp.before.w_q is not None else ""
        w_q_after_str = f"{comp.after.w_q * 60.0:.4f}" if comp.after.w_q is not None else ""
        w_q_red_str = f"{comp.w_q_reduction_pct:.6f}" if comp.w_q_reduction_pct is not None else ""
        l_q_before_str = f"{comp.before.l_q:.6f}" if comp.before.l_q is not None else ""
        l_q_after_str = f"{comp.after.l_q:.6f}" if comp.after.l_q is not None else ""

        writer.writerow(["queueing", group, "deflection_share", f"{comp.deflection_share:.6f}"])
        writer.writerow(["queueing", group, "utilization_before", f"{comp.before.utilization:.6f}"])
        writer.writerow(["queueing", group, "utilization_after", f"{comp.after.utilization:.6f}"])
        writer.writerow(["queueing", group, "p_wait_before", p_wait_before_str])
        writer.writerow(["queueing", group, "p_wait_after", p_wait_after_str])
        writer.writerow(["queueing", group, "w_q_before_min", w_q_before_str])
        writer.writerow(["queueing", group, "w_q_after_min", w_q_after_str])
        writer.writerow(["queueing", group, "w_q_reduction_pct", w_q_red_str])
        writer.writerow(["queueing", group, "l_q_before", l_q_before_str])
        writer.writerow(["queueing", group, "l_q_after", l_q_after_str])

    _emit_queue_rows("base", res.base_queueing)
    aq = res.adjusted_queueing
    writer.writerow(
        [
            "queueing",
            "adjusted_mu_eff",
            "overhead_min_per_doctor_hour",
            f"{aq.overhead_min_per_doctor_hour:.4f}",
        ]
    )
    writer.writerow(
        [
            "queueing",
            "adjusted_mu_eff",
            "effective_mu_per_hour",
            _fmt_csv_float(aq.effective_service_rate, 6),
        ]
    )
    writer.writerow(
        [
            "queueing",
            "adjusted_mu_eff",
            "utilization_after",
            _fmt_csv_float(aq.after.utilization if aq.after is not None else None, 6),
        ]
    )
    writer.writerow(
        [
            "queueing",
            "adjusted_mu_eff",
            "p_wait_after",
            _fmt_csv_float(aq.after.p_wait if aq.after is not None else None, 6),
        ]
    )
    writer.writerow(
        [
            "queueing",
            "adjusted_mu_eff",
            "w_q_after_min",
            _fmt_csv_float(
                aq.after.w_q * 60.0 if aq.after is not None and aq.after.w_q is not None else None,
                4,
            ),
        ]
    )
    writer.writerow(
        [
            "queueing",
            "adjusted_mu_eff",
            "w_q_reduction_pct",
            _fmt_csv_float(aq.w_q_reduction_pct, 6),
        ]
    )
    writer.writerow(
        [
            "queueing",
            "adjusted_mu_eff",
            "l_q_after",
            _fmt_csv_float(aq.after.l_q if aq.after is not None else None, 6),
        ]
    )
    for comp in res.sensitivity_queueing:
        tag = f"sensitivity_{round(comp.deflection_share * 100)}pct"
        _emit_queue_rows(tag, comp)

    return buf.getvalue()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Офлайн-симуляция сопровождения пациентов и расчёт модели очереди M/M/c."
    )
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--patients", type=int, default=50)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--protocols-dir", type=Path, default=DEFAULT_PROTOCOLS_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--queue-servers", type=int, default=3)
    parser.add_argument("--queue-service-rate", type=float, default=4.0)
    parser.add_argument("--queue-arrival-rate", type=float, default=10.5)
    parser.add_argument("--excess-visit-share", type=float, default=0.30)
    parser.add_argument("--no-write", action="store_true")
    return parser.parse_args(list(argv) if argv is not None else None)


def _validate_args(args: argparse.Namespace) -> SimulationConfig:
    if not (1 <= int(args.days) <= 365):
        raise ValueError("--days must be between 1 and 365.")
    if not (1 <= int(args.patients) <= 500):
        raise ValueError("--patients must be between 1 and 500.")
    if int(args.queue_servers) < 1:
        raise ValueError("--queue-servers must be >= 1.")
    if not math.isfinite(float(args.queue_service_rate)) or float(args.queue_service_rate) <= 0.0:
        raise ValueError("--queue-service-rate must be > 0.")
    if not math.isfinite(float(args.queue_arrival_rate)) or float(args.queue_arrival_rate) < 0.0:
        raise ValueError("--queue-arrival-rate must be >= 0.")
    if not math.isfinite(float(args.excess_visit_share)) or not (
        0.0 <= float(args.excess_visit_share) <= 1.0
    ):
        raise ValueError("--excess-visit-share must be between 0.0 and 1.0.")
    protocols_dir: Path = args.protocols_dir
    if not protocols_dir.is_dir():
        raise ValueError(f"Protocols directory not found: {protocols_dir}")
    return SimulationConfig(
        days=int(args.days),
        patients=int(args.patients),
        seed=int(args.seed),
        protocols_dir=protocols_dir,
        output_dir=args.output_dir,
        queue_servers=int(args.queue_servers),
        queue_service_rate=float(args.queue_service_rate),
        queue_arrival_rate=float(args.queue_arrival_rate),
        excess_visit_share=float(args.excess_visit_share),
    )


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parse_args(argv)
        config = _validate_args(args)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    except ValueError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2

    started = time.perf_counter()
    try:
        result = asyncio.run(run_simulation(config))
        md_text = format_markdown_report(result)
        csv_text = format_csv_report(result)
        if not args.no_write:
            _atomic_write_text(config.output_dir / "simulation_report.md", md_text)
            _atomic_write_text(config.output_dir / "simulation_report.csv", csv_text)
    except (DomainError, OSError, ValueError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    om = result.overall_metrics
    sys.stdout.write(
        f"Симуляция завершена ({config.days} дн., {config.patients} пац., seed={config.seed}, "
        f"{elapsed_ms:.1f} мс): reminders={result.total_reminders}, "
        f"lost={result.lost_reminders}, duplicates={result.duplicate_deliveries}, "
        f"dup_events={result.duplicate_adherence_events}, "
        f"adherence={_fmt_pct(om.adherence_rate)}, "
        f"remote_cons={_fmt_pct(result.consultation_remote_rate)}, "
        f"remote_symp={_fmt_pct(result.symptomatic_remote_rate)}, "
        f"quiet_shifted={result.quiet_hours_shifted}, "
        f"w_q_reduction={_fmt_pct(result.base_queueing.w_q_reduction_pct)}.\n"
    )
    if result.gate_failures:
        sys.stderr.write(f"FAIL: {'; '.join(result.gate_failures)}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
