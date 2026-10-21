from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

from domain.errors import ValidationError
from domain.ids import OccurrenceId, PatientId, PlanItemId
from domain.protocol.schema import EscalationPolicySpec, TriageLevel


class EscalationReason(StrEnum):
    MISS_STREAK = "miss_streak"
    LOW_RATE = "low_rate"
    RED_FLAG = "red_flag"
    UNREACHABLE = "unreachable"
    SLA = "sla"
    DELIVERY_DEAD = "delivery_dead"


class EscalationStatus(StrEnum):
    OPEN = "open"
    ACK = "ack"
    CLOSED = "closed"


MIN_CLOSED_FOR_LOW_RATE: int = 5
_EPOCH_DATE: date = date(1970, 1, 1)


def _ensure_utc(value: datetime, *, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValidationError(f"{label} must be a timezone-aware datetime.")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ClosedOccurrenceRecord:
    occurrence_id: OccurrenceId
    plan_item_id: PlanItemId
    due_at: datetime
    closed_at: datetime
    status: Literal["taken", "skipped", "missed"]


@dataclass(frozen=True, slots=True)
class EscalationDecision:
    reason: EscalationReason
    level: TriageLevel
    dedup_key: str
    context: Mapping[str, int | float | str]


@dataclass(frozen=True, slots=True)
class AdherenceEscalationResult:
    consecutive_misses: int
    closed_in_window: int
    adherence_rate_in_window: float | None
    send_soft_nudge: bool
    soft_nudge_missed_count: int | None
    escalations: tuple[EscalationDecision, ...]


def evaluate_adherence_escalation(
    *,
    patient_id: PatientId,
    occurrences: Sequence[ClosedOccurrenceRecord],
    policy: EscalationPolicySpec,
    now: datetime,
    min_closed_for_low_rate: int = MIN_CLOSED_FOR_LOW_RATE,
) -> AdherenceEscalationResult:
    now_utc = _ensure_utc(now, label="now")

    if isinstance(min_closed_for_low_rate, bool) or not isinstance(min_closed_for_low_rate, int):
        raise ValidationError("min_closed_for_low_rate must be an integer (bool is not allowed).")
    if min_closed_for_low_rate < 1:
        raise ValidationError("min_closed_for_low_rate must be >= 1.")

    seen_ids: set[OccurrenceId] = set()
    normalized_records: list[tuple[datetime, datetime, str, ClosedOccurrenceRecord]] = []
    for record in occurrences:
        if record.occurrence_id in seen_ids:
            raise ValidationError(f"Duplicate occurrence_id: {record.occurrence_id}.")
        seen_ids.add(record.occurrence_id)
        due_utc = _ensure_utc(record.due_at, label="record.due_at")
        closed_utc = _ensure_utc(record.closed_at, label="record.closed_at")
        if record.status not in ("taken", "skipped", "missed"):
            raise ValidationError(f"Unsupported closed occurrence status: {record.status!r}.")
        normalized_records.append((due_utc, closed_utc, str(record.occurrence_id), record))

    past_or_now_records = [item for item in normalized_records if item[0] <= now_utc]
    past_or_now_records.sort(key=lambda item: (item[0], item[1], item[2]))

    consecutive_misses = 0
    streak_start_occ_id: OccurrenceId | None = None
    for _, _, _, record in reversed(past_or_now_records):
        if record.status in ("missed", "skipped"):
            consecutive_misses += 1
            streak_start_occ_id = record.occurrence_id
        else:
            break

    send_soft_nudge = consecutive_misses == policy.consecutive_misses - 1
    soft_nudge_missed_count = consecutive_misses if send_soft_nudge else None

    escalations: list[EscalationDecision] = []
    if consecutive_misses >= policy.consecutive_misses and streak_start_occ_id is not None:
        escalations.append(
            EscalationDecision(
                reason=EscalationReason.MISS_STREAK,
                level=TriageLevel.CONTACT_DOCTOR,
                dedup_key=f"miss_streak:{patient_id.hex}:{streak_start_occ_id.hex}",
                context=MappingProxyType(
                    {
                        "consecutive_misses": consecutive_misses,
                        "threshold": policy.consecutive_misses,
                        "streak_start_occurrence_id": str(streak_start_occ_id),
                    }
                ),
            )
        )

    window_start = now_utc - timedelta(days=policy.rate_window_days)
    window_records = [
        record for due_utc, _, _, record in normalized_records if window_start <= due_utc <= now_utc
    ]
    closed_in_window = len(window_records)
    taken_count = sum(1 for record in window_records if record.status == "taken")
    adherence_rate_in_window: float | None = (
        (taken_count / closed_in_window) if closed_in_window > 0 else None
    )

    if (
        closed_in_window >= min_closed_for_low_rate
        and adherence_rate_in_window is not None
        and adherence_rate_in_window < policy.rate_threshold
    ):
        window_bucket = (now_utc.date() - _EPOCH_DATE).days // policy.rate_window_days
        escalations.append(
            EscalationDecision(
                reason=EscalationReason.LOW_RATE,
                level=TriageLevel.CONTACT_DOCTOR,
                dedup_key=f"low_rate:{patient_id.hex}:w{window_bucket}:{policy.rate_window_days}",
                context=MappingProxyType(
                    {
                        "adherence_rate": round(adherence_rate_in_window, 4),
                        "threshold": policy.rate_threshold,
                        "closed_count": closed_in_window,
                        "window_days": policy.rate_window_days,
                    }
                ),
            )
        )

    return AdherenceEscalationResult(
        consecutive_misses=consecutive_misses,
        closed_in_window=closed_in_window,
        adherence_rate_in_window=adherence_rate_in_window,
        send_soft_nudge=send_soft_nudge,
        soft_nudge_missed_count=soft_nudge_missed_count,
        escalations=tuple(escalations),
    )


__all__ = [
    "MIN_CLOSED_FOR_LOW_RATE",
    "AdherenceEscalationResult",
    "ClosedOccurrenceRecord",
    "EscalationDecision",
    "EscalationReason",
    "EscalationStatus",
    "evaluate_adherence_escalation",
]
