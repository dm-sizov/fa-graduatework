from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings, strategies as st
from sqlalchemy.ext.asyncio import AsyncSession

from application.reminders._helpers import materialize_item_in_tx
from domain.errors import ValidationError
from domain.ids import PlanItemId, PlanVersionId
from domain.protocol.schema import ScheduleSpec
from domain.schedule import (
    MIN_QUIET_REMAINING_MINUTES,
    QuietHours,
    materialize_occurrences,
    recompute_next_send_at,
    resolve_local_datetime,
)
from infrastructure.db.models import Patient, PlanItem, PlanVersion


def test_spring_forward_dst_gaps_and_dedup() -> None:
    # America/New_York 2026-03-08: 02:00 -> 03:00 EDT (07:00 UTC)
    ny_sched = ScheduleSpec(times=("02:30",))
    ny_occs = materialize_occurrences(
        schedule=ny_sched,
        window_minutes=60,
        timezone_name="America/New_York",
        now=datetime(2026, 3, 8, 5, 0, tzinfo=UTC),
        horizon_days=1,
        item_key="dose_ny",
    )
    assert len(ny_occs) == 1
    assert ny_occs[0].due_at == datetime(2026, 3, 8, 7, 0, tzinfo=UTC)
    assert ny_occs[0].due_at.astimezone(ZoneInfo("America/New_York")).hour == 3

    # Europe/Berlin 2026-03-29: 02:00 -> 03:00 CEST (01:00 UTC)
    berlin_sched = ScheduleSpec(times=("02:30",))
    berlin_occs = materialize_occurrences(
        schedule=berlin_sched,
        window_minutes=60,
        timezone_name="Europe/Berlin",
        now=datetime(2026, 3, 29, 0, 0, tzinfo=UTC),
        horizon_days=1,
        item_key="dose_berlin",
    )
    assert len(berlin_occs) == 1
    assert berlin_occs[0].due_at == datetime(2026, 3, 29, 1, 0, tzinfo=UTC)
    assert berlin_occs[0].due_at.astimezone(ZoneInfo("Europe/Berlin")).hour == 3

    # Australia/Lord_Howe 2026-10-04: 30-min jump 02:00 -> 02:30+11:00 (15:30 UTC on Oct 3)
    lh_tz = ZoneInfo("Australia/Lord_Howe")
    lh_resolved = resolve_local_datetime(date(2026, 10, 4), time(2, 15), lh_tz)
    assert lh_resolved == datetime(2026, 10, 3, 15, 30, tzinfo=UTC)
    lh_local = lh_resolved.astimezone(lh_tz)
    assert (lh_local.hour, lh_local.minute) == (2, 30)
    assert lh_local.utcoffset() == timedelta(hours=11)

    # Multiple non-existent wall times inside the same gap deduplicate by due_at
    dup_sched = ScheduleSpec(times=("02:15", "02:45"))
    dup_occs = materialize_occurrences(
        schedule=dup_sched,
        window_minutes=60,
        timezone_name="America/New_York",
        now=datetime(2026, 3, 8, 5, 0, tzinfo=UTC),
        horizon_days=1,
        item_key="dose_dup",
    )
    assert len(dup_occs) == 1
    assert dup_occs[0].due_at == datetime(2026, 3, 8, 7, 0, tzinfo=UTC)


def test_fall_back_ambiguous_time_fires_once_at_fold_zero() -> None:
    sched = ScheduleSpec(times=("01:30",))
    occs = materialize_occurrences(
        schedule=sched,
        window_minutes=60,
        timezone_name="America/New_York",
        now=datetime(2026, 11, 1, 4, 0, tzinfo=UTC),
        horizon_days=1,
        item_key="dose_fall",
    )
    assert len(occs) == 1
    assert occs[0].due_at == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    local_due = occs[0].due_at.astimezone(ZoneInfo("America/New_York"))
    assert local_due.utcoffset() == timedelta(hours=-4)
    assert local_due.fold == 0


def test_fall_back_quiet_hours_shifts_fold1_occurrence() -> None:
    sched = ScheduleSpec(
        interval_hours=1,
        anchor_time="00:15",
        start_on=date(2026, 11, 1),
    )
    quiet = QuietHours(start=time(22, 0), end=time(1, 30))
    occs = materialize_occurrences(
        schedule=sched,
        window_minutes=60,
        timezone_name="America/New_York",
        now=datetime(2026, 11, 1, 4, 0, tzinfo=UTC),
        horizon_days=1,
        item_key="hourly_fall",
        quiet_hours=quiet,
    )
    by_due = {occ.due_at: occ for occ in occs}
    fold1_due = datetime(2026, 11, 1, 6, 15, tzinfo=UTC)
    assert fold1_due in by_due
    fold1_occ = by_due[fold1_due]
    assert fold1_occ.shifted_by_quiet_hours is True
    assert fold1_occ.next_send_at == datetime(2026, 11, 1, 6, 30, tzinfo=UTC)


def test_08_pre_1970_dst_date_max_overflow_and_fallback_wraparound() -> None:
    # Pre-1970 spring-forward gap in America/New_York (1969-04-27 02:00 -> 03:00 EDT = 07:00 UTC)
    ny_tz = ZoneInfo("America/New_York")
    resolved_1969 = resolve_local_datetime(date(1969, 4, 27), time(2, 30), ny_tz)
    assert resolved_1969 == datetime(1969, 4, 27, 7, 0, tzinfo=UTC)

    # Calendar overflow near date.max must raise ValidationError, not OverflowError
    with pytest.raises(ValidationError):
        resolve_local_datetime(date.max, time(23, 0), ny_tz)

    with pytest.raises(ValidationError):
        materialize_occurrences(
            schedule=ScheduleSpec(times=("09:00",)),
            window_minutes=60,
            timezone_name="UTC",
            now=datetime(9999, 12, 31, 0, 0, tzinfo=UTC),
            horizon_days=5,
            item_key="overflow_now",
        )

    with pytest.raises(ValidationError):
        materialize_occurrences(
            schedule=ScheduleSpec(
                times=("09:00",),
                start_on=date(9999, 12, 30),
                duration_days=10,
            ),
            window_minutes=60,
            timezone_name="UTC",
            now=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
            horizon_days=1,
            item_key="overflow_duration",
        )

    # Overnight quiet hours (01:45 -> 01:15) wraparound on fall-back night (2026-11-01)
    # 01:50 EDT (fold=0, 05:50 UTC) shifts 25 min forward to 01:15 EST (fold=1, 06:15 UTC)
    wrap_quiet = QuietHours(start=time(1, 45), end=time(1, 15))
    wrap_occs = materialize_occurrences(
        schedule=ScheduleSpec(times=("01:50",)),
        window_minutes=60,
        timezone_name="America/New_York",
        now=datetime(2026, 11, 1, 4, 0, tzinfo=UTC),
        horizon_days=1,
        item_key="wrap_fall",
        quiet_hours=wrap_quiet,
    )
    assert len(wrap_occs) == 1
    assert wrap_occs[0].due_at == datetime(2026, 11, 1, 5, 50, tzinfo=UTC)
    assert wrap_occs[0].shifted_by_quiet_hours is True
    assert wrap_occs[0].next_send_at == datetime(2026, 11, 1, 6, 15, tzinfo=UTC)


def test_quiet_hours_overnight_boundaries_and_daytime() -> None:
    tz_name = "Europe/Moscow"
    tz = ZoneInfo(tz_name)
    overnight = QuietHours(start=time(22, 0), end=time(8, 0))
    sched_0730 = ScheduleSpec(times=("07:30",))
    now = datetime(2026, 5, 10, 0, 0, tzinfo=UTC)

    # 30m left after 08:00 (>= 15m) -> shifted to 08:00
    occs_60 = materialize_occurrences(
        schedule=sched_0730,
        window_minutes=60,
        timezone_name=tz_name,
        now=now,
        horizon_days=1,
        item_key="med",
        quiet_hours=overnight,
    )
    assert len(occs_60) == 1
    assert occs_60[0].shifted_by_quiet_hours is True
    assert occs_60[0].next_send_at.astimezone(tz).time() == time(8, 0)

    # Exact boundary: 15m left after 08:00 -> shifted
    occs_45 = materialize_occurrences(
        schedule=sched_0730,
        window_minutes=45,
        timezone_name=tz_name,
        now=now,
        horizon_days=1,
        item_key="med",
        quiet_hours=overnight,
    )
    assert occs_45[0].shifted_by_quiet_hours is True
    assert occs_45[0].window_end - occs_45[0].next_send_at == timedelta(
        minutes=MIN_QUIET_REMAINING_MINUTES
    )

    # Below boundary: 14m left after 08:00 -> NOT shifted
    occs_44 = materialize_occurrences(
        schedule=sched_0730,
        window_minutes=44,
        timezone_name=tz_name,
        now=now,
        horizon_days=1,
        item_key="med",
        quiet_hours=overnight,
    )
    assert occs_44[0].shifted_by_quiet_hours is False
    assert occs_44[0].next_send_at == occs_44[0].due_at

    # Late evening 23:00 with 60m window (quiet ends next day 08:00) -> NOT shifted
    occs_2300 = materialize_occurrences(
        schedule=ScheduleSpec(times=("23:00",)),
        window_minutes=60,
        timezone_name=tz_name,
        now=now,
        horizon_days=1,
        item_key="med",
        quiet_hours=overnight,
    )
    assert occs_2300[0].shifted_by_quiet_hours is False
    assert occs_2300[0].next_send_at == occs_2300[0].due_at

    # Outside overnight quiet hours (12:00) -> NOT shifted
    occs_1200 = materialize_occurrences(
        schedule=ScheduleSpec(times=("12:00",)),
        window_minutes=60,
        timezone_name=tz_name,
        now=now,
        horizon_days=1,
        item_key="med",
        quiet_hours=overnight,
    )
    assert occs_1200[0].shifted_by_quiet_hours is False

    # Daytime quiet hours 13:00-15:00: 14:30 with 60m window -> shifted to 15:00
    daytime = QuietHours(start=time(13, 0), end=time(15, 0))
    occs_day = materialize_occurrences(
        schedule=ScheduleSpec(times=("14:30",)),
        window_minutes=60,
        timezone_name=tz_name,
        now=now,
        horizon_days=1,
        item_key="med",
        quiet_hours=daytime,
    )
    assert occs_day[0].shifted_by_quiet_hours is True
    assert occs_day[0].next_send_at.astimezone(tz).time() == time(15, 0)


def test_interval_mode_date_filters_and_validation() -> None:
    # Exact 12h UTC spacing across NY spring-forward
    interval_sched = ScheduleSpec(
        interval_hours=12,
        anchor_time="08:00",
        start_on=date(2026, 3, 7),
        duration_days=3,
    )
    pid = PlanItemId(UUID("00000000-0000-0000-0000-000000000001"))
    pvid = PlanVersionId(UUID("00000000-0000-0000-0000-000000000002"))
    occs = materialize_occurrences(
        schedule=interval_sched,
        window_minutes=90,
        timezone_name="America/New_York",
        now=datetime(2026, 3, 7, 12, 0, tzinfo=UTC),
        horizon_days=5,
        item_key="abx",
        plan_item_id=pid,
        plan_version_id=pvid,
    )
    assert len(occs) == 6
    for prev, curr in pairwise(occs):
        assert curr.due_at - prev.due_at == timedelta(hours=12)
    assert occs[0].plan_item_id == pid
    assert occs[0].dedup_key.startswith(f"{pvid}:abx:")

    # Weekday and start_on/end_on filtering (2026-05-04 is Monday = 1)
    weekday_sched = ScheduleSpec(
        times=("09:00",),
        days_of_week=(1, 3, 5),
        start_on=date(2026, 5, 4),
        end_on=date(2026, 5, 8),
    )
    wd_occs = materialize_occurrences(
        schedule=weekday_sched,
        window_minutes=60,
        timezone_name="UTC",
        now=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
        horizon_days=14,
        item_key="mwf",
    )
    assert [o.due_at.date() for o in wd_occs] == [
        date(2026, 5, 4),
        date(2026, 5, 6),
        date(2026, 5, 8),
    ]

    simple_sched = ScheduleSpec(times=("09:00",))
    with pytest.raises(ValidationError):
        materialize_occurrences(
            schedule=simple_sched,
            window_minutes=60,
            timezone_name="UTC",
            now=datetime(2026, 5, 1, 0, 0),
            horizon_days=1,
            item_key="k",
        )

    with pytest.raises(ValidationError):
        materialize_occurrences(
            schedule=simple_sched,
            window_minutes=60,
            timezone_name="Mars/Phobos",
            now=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
            horizon_days=1,
            item_key="k",
        )

    with pytest.raises(ValidationError):
        QuietHours(start=time(8, 0), end=time(8, 0))

    with pytest.raises(ValidationError):
        QuietHours(start=time(8, 0, tzinfo=UTC), end=time(9, 0))

    with pytest.raises(ValidationError):
        QuietHours(start=time(8, 0, 30), end=time(9, 0))

    with pytest.raises(ValidationError):
        materialize_occurrences(
            schedule=simple_sched,
            window_minutes=60,
            timezone_name="UTC",
            now=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
            horizon_days=0,
            item_key="k",
        )

    with pytest.raises(ValidationError):
        materialize_occurrences(
            schedule=simple_sched,
            window_minutes=True,
            timezone_name="UTC",
            now=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
            horizon_days=1,
            item_key="k",
        )

    with pytest.raises(ValidationError):
        materialize_occurrences(
            schedule=simple_sched,
            window_minutes=60,
            timezone_name="UTC",
            now=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
            horizon_days=1,
            item_key="   ",
        )


_TZ_STRATEGY = st.sampled_from(
    ("UTC", "Europe/Moscow", "America/New_York", "Europe/Berlin", "Australia/Lord_Howe")
)
_DST_BASE_DATES = st.sampled_from(
    (
        datetime(2026, 3, 7, 0, 0, tzinfo=UTC),
        datetime(2026, 3, 28, 0, 0, tzinfo=UTC),
        datetime(2026, 10, 3, 0, 0, tzinfo=UTC),
        datetime(2026, 10, 31, 0, 0, tzinfo=UTC),
        datetime(2026, 6, 15, 12, 30, tzinfo=UTC),
    )
)
_HHMM_STRATEGY = st.builds(
    lambda h, m: f"{h:02d}:{m:02d}",
    st.integers(min_value=0, max_value=23),
    st.sampled_from((0, 15, 30, 45)),
)
_QUIET_STRATEGY = st.one_of(
    st.none(),
    st.sampled_from(
        (
            QuietHours(start=time(22, 0), end=time(8, 0)),
            QuietHours(start=time(13, 0), end=time(15, 0)),
            QuietHours(start=time(0, 0), end=time(6, 0)),
        )
    ),
)


@settings(derandomize=True, deadline=None, max_examples=80)
@given(
    timezone_name=_TZ_STRATEGY,
    now=_DST_BASE_DATES,
    times_list=st.lists(_HHMM_STRATEGY, min_size=1, max_size=4, unique=True),
    window_minutes=st.integers(min_value=15, max_value=720),
    horizon_days=st.integers(min_value=1, max_value=30),
    quiet_hours=_QUIET_STRATEGY,
)
def test_schedule_materializer_invariants_property(
    timezone_name: str,
    now: datetime,
    times_list: list[str],
    window_minutes: int,
    horizon_days: int,
    quiet_hours: QuietHours | None,
) -> None:
    schedule = ScheduleSpec(times=tuple(times_list))
    occs = materialize_occurrences(
        schedule=schedule,
        window_minutes=window_minutes,
        timezone_name=timezone_name,
        now=now,
        horizon_days=horizon_days,
        item_key="prop_item",
        quiet_hours=quiet_hours,
    )
    occs_repeat = materialize_occurrences(
        schedule=schedule,
        window_minutes=window_minutes,
        timezone_name=timezone_name,
        now=now,
        horizon_days=horizon_days,
        item_key="prop_item",
        quiet_hours=quiet_hours,
    )
    assert occs == occs_repeat

    horizon_end = now + timedelta(days=horizon_days)
    due_list = [o.due_at for o in occs]
    assert due_list == sorted(set(due_list))

    for occ in occs:
        assert occ.due_at.tzinfo == UTC
        assert occ.next_send_at.tzinfo == UTC
        assert occ.window_end.tzinfo == UTC
        assert now <= occ.due_at < horizon_end
        assert occ.due_at <= occ.next_send_at < occ.window_end
        assert occ.window_end == occ.due_at + timedelta(minutes=window_minutes)
        if occ.shifted_by_quiet_hours:
            assert occ.window_end - occ.next_send_at >= timedelta(
                minutes=MIN_QUIET_REMAINING_MINUTES
            )


def test_recompute_next_send_at_quiet_hours_and_dst() -> None:
    due_msk = datetime(2026, 5, 10, 4, 30, tzinfo=UTC)  # 07:30 Europe/Moscow
    assert (
        recompute_next_send_at(
            due_at=due_msk,
            window_end=due_msk + timedelta(minutes=60),
            quiet_hours=None,
            timezone_name="Europe/Moscow",
        )
        == due_msk
    )

    # Overnight quiet hours 22:00-08:00 shift 07:30 -> 08:00 when >= 15 min remain
    overnight = QuietHours(start=time(22, 0), end=time(8, 0))
    shifted = recompute_next_send_at(
        due_at=due_msk,
        window_end=due_msk + timedelta(minutes=60),
        quiet_hours=overnight,
        timezone_name="Europe/Moscow",
    )
    assert shifted == datetime(2026, 5, 10, 5, 0, tzinfo=UTC)

    # Remaining window < 15 min after quiet end -> stays at due_at
    not_shifted = recompute_next_send_at(
        due_at=due_msk,
        window_end=due_msk + timedelta(minutes=44),
        quiet_hours=overnight,
        timezone_name="Europe/Moscow",
    )
    assert not_shifted == due_msk

    due_day = datetime(2026, 5, 10, 11, 30, tzinfo=UTC)  # 14:30 Europe/Moscow
    assert recompute_next_send_at(
        due_at=due_day,
        window_end=due_day + timedelta(minutes=60),
        quiet_hours=QuietHours(start=time(13, 0), end=time(15, 0)),
        timezone_name="Europe/Moscow",
    ) == datetime(2026, 5, 10, 12, 0, tzinfo=UTC)

    # Spring-forward DST gap in America/New_York (2026-03-08 02:00 -> 03:00 EDT = 07:00 UTC)
    # 01:30 EST = 06:30 UTC; quiet end 02:30 resolves to 03:00 EDT = 07:00 UTC
    ny_spring_due = datetime(2026, 3, 8, 6, 30, tzinfo=UTC)
    assert recompute_next_send_at(
        due_at=ny_spring_due,
        window_end=ny_spring_due + timedelta(minutes=90),
        quiet_hours=QuietHours(start=time(1, 0), end=time(2, 30)),
        timezone_name="America/New_York",
    ) == datetime(2026, 3, 8, 7, 0, tzinfo=UTC)

    # Fall-back DST wraparound (2026-11-01): 01:50 EDT (05:50 UTC) -> 01:15 EST (06:15 UTC)
    ny_fall_due = datetime(2026, 11, 1, 5, 50, tzinfo=UTC)
    assert recompute_next_send_at(
        due_at=ny_fall_due,
        window_end=ny_fall_due + timedelta(minutes=60),
        quiet_hours=QuietHours(start=time(1, 45), end=time(1, 15)),
        timezone_name="America/New_York",
    ) == datetime(2026, 11, 1, 6, 15, tzinfo=UTC)

    with pytest.raises(ValidationError):
        recompute_next_send_at(
            due_at=datetime(2026, 5, 10, 7, 30),
            window_end=due_msk + timedelta(minutes=60),
            quiet_hours=overnight,
            timezone_name="Europe/Moscow",
        )
    with pytest.raises(ValidationError):
        recompute_next_send_at(
            due_at=due_msk,
            window_end=datetime(2026, 5, 10, 8, 30),
            quiet_hours=overnight,
            timezone_name="Europe/Moscow",
        )
    with pytest.raises(ValidationError):
        recompute_next_send_at(
            due_at=due_msk,
            window_end=due_msk + timedelta(minutes=60),
            quiet_hours=overnight,
            timezone_name="Mars/Phobos",
        )
    with pytest.raises(ValidationError):
        recompute_next_send_at(
            due_at=due_msk,
            window_end=due_msk + timedelta(minutes=60),
            quiet_hours=overnight,
            timezone_name="   ",
        )


def test_interval_mode_without_start_on_includes_pre_anchor_slots_and_duration_days() -> None:
    # 6h interval from 08:00 starting at 00:30 MSK must include 02:00 MSK
    schedule = ScheduleSpec(
        interval_hours=6,
        anchor_time="08:00",
        duration_days=2,
    )
    now_utc = datetime(2026, 6, 10, 21, 30, tzinfo=UTC)  # 2026-06-11 00:30 Europe/Moscow
    occs = materialize_occurrences(
        schedule=schedule,
        window_minutes=60,
        timezone_name="Europe/Moscow",
        now=now_utc,
        horizon_days=5,
        item_key="abx_6h",
    )
    local_hours = [(occ.due_at + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M") for occ in occs]
    assert "2026-06-11 02:00" in local_hours
    # duration_days=2 from 2026-06-11 covers June 11-12 only
    assert all(ts.startswith(("2026-06-11", "2026-06-12")) for ts in local_hours)
    assert len(local_hours) == 8


async def test_def017_interval_schedule_uses_stable_version_start_on_across_dst() -> None:

    patient = Patient(
        id=uuid4(),
        pseudo_id=uuid4(),
        doctor_id=uuid4(),
        display_name="DST Interval Patient",
        timezone="America/New_York",
        status="active",
        show_medication_names=False,
        created_at=datetime(2026, 3, 7, 13, 0, tzinfo=UTC),
    )
    version = PlanVersion(
        id=uuid4(),
        plan_id=uuid4(),
        number=1,
        author_doctor_id=patient.doctor_id,
        change_note="",
        triage_default_level="ok",
        created_at=datetime(2026, 3, 7, 13, 0, tzinfo=UTC),  # 2026-03-07 08:00 EST
    )
    item = PlanItem(
        id=uuid4(),
        plan_version_id=version.id,
        kind="medication",
        title="Антибиотик",
        instructions="Каждые 12 часов",
        schedule={"interval_hours": 12, "anchor_time": "08:00"},
        window_minutes=60,
        remind_policy={
            "repeat_count": 1,
            "repeat_every_min": 15,
            "max_snoozes": 1,
            "snooze_minutes": 15,
        },
        escalation_policy={"consecutive_misses": 3, "rate_threshold": 0.7, "rate_window_days": 7},
    )

    def _collect_due_ats() -> tuple[list[datetime], object]:
        captured: list[datetime] = []

        class _InsertSession:
            async def execute(self, stmt: object) -> SimpleNamespace:
                params = stmt.compile().params  # type: ignore[attr-defined]
                captured.append(params["due_at"])
                return SimpleNamespace(
                    first=lambda: (params["id"], params["next_send_at"], params["window_end"])
                )

        return captured, _InsertSession()

    # Run 1 before DST transition (2026-03-07 12:00 UTC)
    due_day1, sess1 = _collect_due_ats()
    await materialize_item_in_tx(
        cast(AsyncSession, sess1),
        patient=patient,
        version=version,
        item=item,
        now=datetime(2026, 3, 7, 12, 0, tzinfo=UTC),
        horizon_days=3,
        quiet_hours=None,
    )

    # Run 2 after DST transition (2026-03-08 12:00 UTC)
    due_day2, sess2 = _collect_due_ats()
    await materialize_item_in_tx(
        cast(AsyncSession, sess2),
        patient=patient,
        version=version,
        item=item,
        now=datetime(2026, 3, 8, 12, 0, tzinfo=UTC),
        horizon_days=2,
        quiet_hours=None,
    )

    # Overlapping slots from Day 2 must align identically with Day 1 (exact 12h UTC grid, no shift)
    overlap_day1 = [dt for dt in due_day1 if dt >= datetime(2026, 3, 8, 12, 0, tzinfo=UTC)]
    assert len(overlap_day1) >= 2
    assert due_day2[: len(overlap_day1)] == overlap_day1
