from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time as wall_time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from domain.errors import ValidationError
from domain.ids import PlanItemId, PlanVersionId
from domain.protocol.schema import ScheduleSpec

MIN_QUIET_REMAINING_MINUTES: int = 15


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValidationError("Naive datetime is forbidden; pass a timezone-aware datetime.")
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValidationError("Datetime overflowed UTC calendar bounds.") from exc


def _parse_hhmm(raw: str) -> wall_time:
    hour_str, minute_str = raw.split(":")
    return wall_time(hour=int(hour_str), minute=int(minute_str))


@dataclass(frozen=True, slots=True)
class QuietHours:
    start: wall_time
    end: wall_time

    def __post_init__(self) -> None:
        if self.start.tzinfo is not None or self.end.tzinfo is not None:
            raise ValidationError("QuietHours start and end must be naive local times.")
        if (
            self.start.second != 0
            or self.start.microsecond != 0
            or self.end.second != 0
            or self.end.microsecond != 0
        ):
            raise ValidationError("QuietHours start and end must have zero seconds/microseconds.")
        if self.start == self.end:
            raise ValidationError("QuietHours start and end must not be equal.")


@dataclass(frozen=True, slots=True)
class MaterializedOccurrence:
    plan_item_id: PlanItemId | None
    item_key: str
    due_at: datetime
    next_send_at: datetime
    window_end: datetime
    shifted_by_quiet_hours: bool
    dedup_key: str


def resolve_local_datetime(local_date: date, local_time: wall_time, tz: ZoneInfo) -> datetime:
    if local_time.tzinfo is not None:
        raise ValidationError("local_time must be a naive wall-clock time.")
    try:
        naive = datetime.combine(local_date, local_time)
        dt0 = naive.replace(tzinfo=tz, fold=0)
        utc0 = dt0.astimezone(UTC)
        roundtrip = utc0.astimezone(tz)
        if roundtrip.replace(tzinfo=None) == naive:
            return utc0

        dt1 = naive.replace(tzinfo=tz, fold=1)
        lo = dt1.astimezone(UTC)
        hi = utc0
        if lo > hi:
            lo, hi = hi, lo
        post_offset = hi.astimezone(tz).utcoffset()

        lo_base = lo.replace(microsecond=0)
        hi_base = hi.replace(microsecond=0) + (
            timedelta(seconds=1) if hi.microsecond else timedelta(0)
        )
        lo_sec = 0
        hi_sec = int((hi_base - lo_base).total_seconds())
        while lo_sec < hi_sec:
            mid = (lo_sec + hi_sec) // 2
            if (lo_base + timedelta(seconds=mid)).astimezone(tz).utcoffset() == post_offset:
                hi_sec = mid
            else:
                lo_sec = mid + 1
        return lo_base + timedelta(seconds=lo_sec)
    except OverflowError as exc:
        raise ValidationError("Local datetime resolution overflowed calendar bounds.") from exc


def _apply_quiet_hours(
    due_utc: datetime,
    window_end_utc: datetime,
    quiet_hours: QuietHours | None,
    tz: ZoneInfo,
) -> tuple[datetime, bool]:
    if quiet_hours is None:
        return (due_utc, False)

    local_due = due_utc.astimezone(tz)
    t_due = wall_time(
        hour=local_due.hour,
        minute=local_due.minute,
        second=local_due.second,
        microsecond=local_due.microsecond,
    )

    if quiet_hours.start > quiet_hours.end:
        if t_due >= quiet_hours.start:
            if local_due.fold == 0:
                same_day_naive = datetime.combine(local_due.date(), quiet_hours.end)
                same_day_fold1 = same_day_naive.replace(tzinfo=tz, fold=1).astimezone(UTC)
                if (
                    same_day_fold1.astimezone(tz).replace(tzinfo=None) == same_day_naive
                    and same_day_fold1 > due_utc
                ):
                    if (window_end_utc - same_day_fold1) >= timedelta(
                        minutes=MIN_QUIET_REMAINING_MINUTES
                    ):
                        return (same_day_fold1, True)
                    return (due_utc, False)
            end_date = local_due.date() + timedelta(days=1)
        elif t_due < quiet_hours.end:
            end_date = local_due.date()
        else:
            return (due_utc, False)
    else:
        if quiet_hours.start <= t_due < quiet_hours.end:
            end_date = local_due.date()
        else:
            return (due_utc, False)

    quiet_end_utc = resolve_local_datetime(end_date, quiet_hours.end, tz)
    if quiet_end_utc <= due_utc:
        naive_end = datetime.combine(end_date, quiet_hours.end)
        fold1_utc = naive_end.replace(tzinfo=tz, fold=1).astimezone(UTC)
        if fold1_utc.astimezone(tz).replace(tzinfo=None) == naive_end and fold1_utc > due_utc:
            quiet_end_utc = fold1_utc
    if quiet_end_utc > due_utc and (window_end_utc - quiet_end_utc) >= timedelta(
        minutes=MIN_QUIET_REMAINING_MINUTES
    ):
        return (quiet_end_utc, True)
    return (due_utc, False)


def recompute_next_send_at(
    *,
    due_at: datetime,
    window_end: datetime,
    quiet_hours: QuietHours | None,
    timezone_name: str,
) -> datetime:
    due_utc = _ensure_utc(due_at)
    window_end_utc = _ensure_utc(window_end)
    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise ValidationError("timezone_name must be a non-blank IANA timezone string.")
    try:
        tz = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ValidationError(f"Invalid IANA timezone: {timezone_name!r}.") from exc
    try:
        next_send_at, _ = _apply_quiet_hours(due_utc, window_end_utc, quiet_hours, tz)
        return next_send_at
    except OverflowError as exc:
        raise ValidationError("Schedule datetime calculation overflowed calendar bounds.") from exc


def _date_in_range(d: date, start_on: date | None, end_on: date | None) -> bool:
    if start_on is not None and d < start_on:
        return False
    return not (end_on is not None and d > end_on)


def materialize_occurrences(
    *,
    schedule: ScheduleSpec,
    window_minutes: int,
    timezone_name: str,
    now: datetime,
    horizon_days: int,
    item_key: str,
    plan_item_id: PlanItemId | None = None,
    quiet_hours: QuietHours | None = None,
    plan_version_id: PlanVersionId | None = None,
) -> tuple[MaterializedOccurrence, ...]:
    now_utc = _ensure_utc(now)

    if isinstance(horizon_days, bool) or not isinstance(horizon_days, int):
        raise ValidationError("horizon_days must be an integer (bool is not allowed).")
    if horizon_days < 1 or horizon_days > 365:
        raise ValidationError("horizon_days must be between 1 and 365.")

    if isinstance(window_minutes, bool) or not isinstance(window_minutes, int):
        raise ValidationError("window_minutes must be an integer (bool is not allowed).")
    if window_minutes < 15 or window_minutes > 720:
        raise ValidationError("window_minutes must be between 15 and 720.")

    if not isinstance(item_key, str) or not item_key.strip() or len(item_key) > 64:
        raise ValidationError("item_key must be a non-blank string of length 1..64.")

    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise ValidationError("timezone_name must be a non-blank IANA timezone string.")
    try:
        tz = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ValidationError(f"Invalid IANA timezone: {timezone_name!r}.") from exc

    try:
        horizon_end = now_utc + timedelta(days=horizon_days)
        local_now_date = now_utc.astimezone(tz).date()
        effective_start_date: date | None = schedule.start_on
        duration_anchor_date = (
            schedule.start_on if schedule.start_on is not None else local_now_date
        )
        duration_end_date: date | None = (
            duration_anchor_date + timedelta(days=schedule.duration_days - 1)
            if schedule.duration_days is not None
            else None
        )
        if schedule.end_on is not None and duration_end_date is not None:
            effective_end_date: date | None = min(schedule.end_on, duration_end_date)
        elif schedule.end_on is not None:
            effective_end_date = schedule.end_on
        else:
            effective_end_date = duration_end_date

        allowed_weekdays = frozenset(schedule.days_of_week)
        candidate_dues: list[datetime] = []

        if schedule.times:
            parsed_times = tuple(_parse_hhmm(raw) for raw in schedule.times)
            start_local_date = now_utc.astimezone(tz).date() - timedelta(days=1)
            end_local_date = horizon_end.astimezone(tz).date() + timedelta(days=1)
            cur_date = start_local_date
            while cur_date <= end_local_date:
                if cur_date.isoweekday() in allowed_weekdays and _date_in_range(
                    cur_date, effective_start_date, effective_end_date
                ):
                    for parsed_time in parsed_times:
                        candidate_dues.append(resolve_local_datetime(cur_date, parsed_time, tz))
                cur_date += timedelta(days=1)
        else:
            if schedule.interval_hours is None or schedule.anchor_time is None:
                raise ValidationError(
                    "Interval schedule requires both interval_hours and anchor_time."
                )
            anchor_date = (
                schedule.start_on
                if schedule.start_on is not None
                else local_now_date - timedelta(days=1)
            )
            anchor_utc = resolve_local_datetime(anchor_date, _parse_hhmm(schedule.anchor_time), tz)
            step = timedelta(hours=schedule.interval_hours)
            k_start = (now_utc - anchor_utc) // step
            if schedule.start_on is not None:
                k_start = max(0, k_start)
            while anchor_utc + k_start * step < now_utc:
                k_start += 1
            cand = anchor_utc + k_start * step
            while cand < horizon_end:
                local_cand = cand.astimezone(tz)
                if local_cand.isoweekday() in allowed_weekdays and _date_in_range(
                    local_cand.date(), effective_start_date, effective_end_date
                ):
                    candidate_dues.append(cand)
                cand += step

        unique_dues = sorted({due for due in candidate_dues if now_utc <= due < horizon_end})
        window_delta = timedelta(minutes=window_minutes)
        results: list[MaterializedOccurrence] = []
        for due_utc in unique_dues:
            window_end = due_utc + window_delta
            next_send_at, shifted = _apply_quiet_hours(due_utc, window_end, quiet_hours, tz)
            ts_tag = due_utc.strftime("%Y%m%dT%H%M%SZ")
            dedup_key = (
                f"{plan_version_id}:{item_key}:{ts_tag}"
                if plan_version_id is not None
                else f"{item_key}:{ts_tag}"
            )
            results.append(
                MaterializedOccurrence(
                    plan_item_id=plan_item_id,
                    item_key=item_key,
                    due_at=due_utc,
                    next_send_at=next_send_at,
                    window_end=window_end,
                    shifted_by_quiet_hours=shifted,
                    dedup_key=dedup_key,
                )
            )
        return tuple(results)
    except OverflowError as exc:
        raise ValidationError("Schedule datetime calculation overflowed calendar bounds.") from exc


__all__ = [
    "MIN_QUIET_REMAINING_MINUTES",
    "MaterializedOccurrence",
    "QuietHours",
    "materialize_occurrences",
    "recompute_next_send_at",
    "resolve_local_datetime",
]
