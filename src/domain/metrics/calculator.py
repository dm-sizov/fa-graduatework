from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from domain.errors import ValidationError


def _require_nonneg_int(v: object, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValidationError(f"{name} must be a non-negative integer (bool is not allowed).")
    if v < 0:
        raise ValidationError(f"{name} must be >= 0.")
    return v


def _ensure_aware_utc(dt: datetime, name: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValidationError(f"{name} must be a timezone-aware datetime.")
    return dt.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class DeliveryLatencySample:
    due_at: datetime
    sent_at: datetime


@dataclass(frozen=True, slots=True)
class ResponseTimeSample:
    created_at: datetime
    first_response_at: datetime


@dataclass(frozen=True, slots=True)
class OverviewMetrics:
    adherence_rate: float | None
    on_time_rate: float | None
    delivery_within_60s_rate: float | None
    remote_resolution_rate: float | None
    avg_first_response_min: float | None


def compute_adherence_rate(*, taken: int, skipped: int, missed: int) -> float | None:
    t_val = _require_nonneg_int(taken, "taken")
    s_val = _require_nonneg_int(skipped, "skipped")
    m_val = _require_nonneg_int(missed, "missed")
    denom = t_val + s_val + m_val
    if denom == 0:
        return None
    return t_val / denom


def compute_on_time_rate(*, taken_on_time: int, total_closed: int) -> float | None:
    on_time = _require_nonneg_int(taken_on_time, "taken_on_time")
    total = _require_nonneg_int(total_closed, "total_closed")
    if on_time > total:
        raise ValidationError("taken_on_time must be <= total_closed.")
    if total == 0:
        return None
    return on_time / total


def compute_delivery_within_60s_rate(
    samples: Sequence[DeliveryLatencySample],
    *,
    sla_seconds: float = 60.0,
) -> float | None:
    if isinstance(sla_seconds, bool) or not isinstance(sla_seconds, (int, float)):
        raise ValidationError("sla_seconds must be a finite positive number.")
    try:
        sla_f = float(sla_seconds)
    except OverflowError as exc:
        raise ValidationError("sla_seconds overflows finite float range.") from exc
    if not math.isfinite(sla_f) or sla_f <= 0.0:
        raise ValidationError("sla_seconds must be a finite positive number.")

    if not samples:
        return None

    within = 0
    for sample in samples:
        due_utc = _ensure_aware_utc(sample.due_at, "sample.due_at")
        sent_utc = _ensure_aware_utc(sample.sent_at, "sample.sent_at")
        delta_sec = (sent_utc - due_utc).total_seconds()
        if delta_sec < 0.0:
            raise ValidationError("sent_at must be >= due_at.")
        if delta_sec <= sla_f:
            within += 1
    return within / len(samples)


def compute_remote_resolution_rate(
    *,
    triage_ok: int,
    triage_watch: int,
    consultations_remote_resolved: int,
    total_resolved_inquiries: int,
) -> float | None:
    ok_val = _require_nonneg_int(triage_ok, "triage_ok")
    watch_val = _require_nonneg_int(triage_watch, "triage_watch")
    cons_val = _require_nonneg_int(
        consultations_remote_resolved,
        "consultations_remote_resolved",
    )
    total_val = _require_nonneg_int(total_resolved_inquiries, "total_resolved_inquiries")
    numerator = ok_val + watch_val + cons_val
    if numerator > total_val:
        raise ValidationError(
            "triage_ok + triage_watch + consultations_remote_resolved "
            "must be <= total_resolved_inquiries."
        )
    if total_val == 0:
        return None
    return numerator / total_val


def compute_avg_first_response_min(samples: Sequence[ResponseTimeSample]) -> float | None:
    if not samples:
        return None

    durations_min: list[float] = []
    for sample in samples:
        created_utc = _ensure_aware_utc(sample.created_at, "sample.created_at")
        responded_utc = _ensure_aware_utc(sample.first_response_at, "sample.first_response_at")
        delta_sec = (responded_utc - created_utc).total_seconds()
        if delta_sec < 0.0:
            raise ValidationError("first_response_at must be >= created_at.")
        durations_min.append(delta_sec / 60.0)
    return math.fsum(durations_min) / len(durations_min)


def calculate_overview_metrics(
    *,
    taken: int,
    skipped: int,
    missed: int,
    taken_on_time: int,
    delivery_samples: Sequence[DeliveryLatencySample],
    triage_ok: int,
    triage_watch: int,
    consultations_remote_resolved: int,
    total_resolved_inquiries: int,
    response_samples: Sequence[ResponseTimeSample],
    delivery_sla_seconds: float = 60.0,
) -> OverviewMetrics:
    t_val = _require_nonneg_int(taken, "taken")
    s_val = _require_nonneg_int(skipped, "skipped")
    m_val = _require_nonneg_int(missed, "missed")
    on_time_val = _require_nonneg_int(taken_on_time, "taken_on_time")
    if on_time_val > t_val:
        raise ValidationError("taken_on_time must be <= taken.")
    total_closed = t_val + s_val + m_val

    return OverviewMetrics(
        adherence_rate=compute_adherence_rate(taken=t_val, skipped=s_val, missed=m_val),
        on_time_rate=compute_on_time_rate(taken_on_time=on_time_val, total_closed=total_closed),
        delivery_within_60s_rate=compute_delivery_within_60s_rate(
            delivery_samples,
            sla_seconds=delivery_sla_seconds,
        ),
        remote_resolution_rate=compute_remote_resolution_rate(
            triage_ok=triage_ok,
            triage_watch=triage_watch,
            consultations_remote_resolved=consultations_remote_resolved,
            total_resolved_inquiries=total_resolved_inquiries,
        ),
        avg_first_response_min=compute_avg_first_response_min(response_samples),
    )


__all__ = [
    "DeliveryLatencySample",
    "OverviewMetrics",
    "ResponseTimeSample",
    "calculate_overview_metrics",
    "compute_adherence_rate",
    "compute_avg_first_response_min",
    "compute_delivery_within_60s_rate",
    "compute_on_time_rate",
    "compute_remote_resolution_rate",
]
