from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

import pytest
from hypothesis import given, settings, strategies as st

from domain.errors import ValidationError
from domain.escalation import (
    ClosedOccurrenceRecord,
    EscalationReason,
    EscalationStatus,
    evaluate_adherence_escalation,
)
from domain.ids import OccurrenceId, PatientId, PlanItemId
from domain.protocol.schema import EscalationPolicySpec, TriageLevel

_PATIENT_ID = PatientId(UUID("10000000-0000-0000-0000-000000000001"))
_PLAN_ITEM_ID = PlanItemId(UUID("20000000-0000-0000-0000-000000000001"))
_NOW = datetime(2026, 5, 20, 18, 0, tzinfo=UTC)


def _occ(
    index: int,
    status: Literal["taken", "skipped", "missed"],
    *,
    hours_ago: int,
) -> ClosedOccurrenceRecord:
    due = _NOW - timedelta(hours=hours_ago)
    return ClosedOccurrenceRecord(
        occurrence_id=OccurrenceId(UUID(int=1000 + index)),
        plan_item_id=_PLAN_ITEM_ID,
        due_at=due,
        closed_at=due + timedelta(minutes=30),
        status=status,
    )


def test_miss_streak_nudge_idempotent_dedup_and_reset() -> None:
    policy = EscalationPolicySpec(consecutive_misses=3, rate_threshold=0.6, rate_window_days=7)

    res0 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=(),
        policy=policy,
        now=_NOW,
    )
    assert res0.consecutive_misses == 0
    assert res0.send_soft_nudge is False
    assert res0.soft_nudge_missed_count is None
    assert res0.escalations == ()
    assert EscalationStatus.OPEN == "open"

    res1 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=(_occ(1, "missed", hours_ago=12),),
        policy=policy,
        now=_NOW,
    )
    assert res1.consecutive_misses == 1
    assert res1.send_soft_nudge is False
    assert res1.escalations == ()

    # 2 misses (K - 1) -> soft nudge only
    res2 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=(
            _occ(1, "missed", hours_ago=24),
            _occ(2, "skipped", hours_ago=12),
        ),
        policy=policy,
        now=_NOW,
    )
    assert res2.consecutive_misses == 2
    assert res2.send_soft_nudge is True
    assert res2.soft_nudge_missed_count == 2
    assert res2.escalations == ()

    # 3 misses mixing missed + skipped -> MISS_STREAK escalation, no nudge
    streak3 = (
        _occ(1, "missed", hours_ago=36),
        _occ(2, "skipped", hours_ago=24),
        _occ(3, "missed", hours_ago=12),
    )
    res3 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=streak3,
        policy=policy,
        now=_NOW,
    )
    assert res3.consecutive_misses == 3
    assert res3.send_soft_nudge is False
    assert res3.soft_nudge_missed_count is None
    assert len(res3.escalations) == 1
    esc3 = res3.escalations[0]
    assert esc3.reason is EscalationReason.MISS_STREAK
    assert esc3.level is TriageLevel.CONTACT_DOCTOR
    assert len(esc3.dedup_key) <= 128

    # 4th miss on same streak -> SAME dedup_key (idempotent)
    streak4 = (*streak3, _occ(4, "skipped", hours_ago=6))
    res4 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=streak4,
        policy=policy,
        now=_NOW,
    )
    assert res4.consecutive_misses == 4
    assert res4.escalations[0].dedup_key == esc3.dedup_key

    res_reset = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=(*streak4, _occ(5, "taken", hours_ago=3)),
        policy=policy,
        now=_NOW,
    )
    assert res_reset.consecutive_misses == 0
    assert res_reset.send_soft_nudge is False

    # New streak after "taken" gets a NEW dedup_key
    new_streak = (
        *streak4,
        _occ(5, "taken", hours_ago=5),
        _occ(6, "missed", hours_ago=4),
        _occ(7, "missed", hours_ago=3),
        _occ(8, "missed", hours_ago=2),
    )
    res_new = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=new_streak,
        policy=policy,
        now=_NOW,
    )
    miss_escs = [e for e in res_new.escalations if e.reason is EscalationReason.MISS_STREAK]
    assert len(miss_escs) == 1
    assert miss_escs[0].dedup_key != esc3.dedup_key


def test_low_rate_window_ordering_and_validation() -> None:
    policy = EscalationPolicySpec(consecutive_misses=3, rate_threshold=0.6, rate_window_days=7)

    # 4 closed occs at 25% (< 0.6) -> NO low_rate because < 5 closed
    occs_4 = (
        _occ(1, "missed", hours_ago=48),
        _occ(2, "missed", hours_ago=36),
        _occ(3, "taken", hours_ago=24),
        _occ(4, "missed", hours_ago=12),
    )
    res_4 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=occs_4,
        policy=policy,
        now=_NOW,
    )
    assert res_4.closed_in_window == 4
    assert res_4.adherence_rate_in_window == pytest.approx(0.25)
    assert all(e.reason is not EscalationReason.LOW_RATE for e in res_4.escalations)

    # 5 closed occs at 40% (< 0.6) -> LOW_RATE escalation
    occs_5_low = (
        _occ(1, "taken", hours_ago=60),
        _occ(2, "missed", hours_ago=48),
        _occ(3, "missed", hours_ago=36),
        _occ(4, "taken", hours_ago=24),
        _occ(5, "missed", hours_ago=12),
    )
    res_5_low = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=occs_5_low,
        policy=policy,
        now=_NOW,
    )
    assert res_5_low.closed_in_window == 5
    assert res_5_low.adherence_rate_in_window == pytest.approx(0.4)
    assert len(res_5_low.escalations) == 1
    assert res_5_low.escalations[0].reason is EscalationReason.LOW_RATE
    assert len(res_5_low.escalations[0].dedup_key) <= 128

    # 5 closed occs at exactly 60% (== 0.6) -> NO low_rate (strict <)
    occs_5_exact = (
        _occ(1, "taken", hours_ago=60),
        _occ(2, "taken", hours_ago=48),
        _occ(3, "missed", hours_ago=36),
        _occ(4, "missed", hours_ago=24),
        _occ(5, "taken", hours_ago=12),
    )
    res_5_exact = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=occs_5_exact,
        policy=policy,
        now=_NOW,
    )
    assert res_5_exact.adherence_rate_in_window == pytest.approx(0.6)
    assert res_5_exact.escalations == ()

    # Occurrences outside D-day window are excluded from low_rate window
    occs_outside = (
        _occ(1, "missed", hours_ago=24 * 10),
        _occ(2, "missed", hours_ago=24 * 9),
        _occ(3, "missed", hours_ago=24 * 8),
        _occ(4, "taken", hours_ago=24),
        _occ(5, "taken", hours_ago=12),
    )
    res_outside = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=occs_outside,
        policy=policy,
        now=_NOW,
    )
    assert res_outside.closed_in_window == 2
    assert res_outside.adherence_rate_in_window == pytest.approx(1.0)
    assert res_outside.escalations == ()

    # Simultaneous MISS_STREAK + LOW_RATE ordered (MISS_STREAK, LOW_RATE)
    occs_both = (
        _occ(1, "taken", hours_ago=60),
        _occ(2, "taken", hours_ago=48),
        _occ(3, "missed", hours_ago=36),
        _occ(4, "skipped", hours_ago=24),
        _occ(5, "missed", hours_ago=12),
    )
    res_both = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=occs_both,
        policy=policy,
        now=_NOW,
    )
    assert [e.reason for e in res_both.escalations] == [
        EscalationReason.MISS_STREAK,
        EscalationReason.LOW_RATE,
    ]

    with pytest.raises(ValidationError):
        evaluate_adherence_escalation(
            patient_id=_PATIENT_ID,
            occurrences=(),
            policy=policy,
            now=datetime(2026, 5, 20, 18, 0),
        )
    with pytest.raises(ValidationError):
        evaluate_adherence_escalation(
            patient_id=_PATIENT_ID,
            occurrences=(),
            policy=policy,
            now=_NOW,
            min_closed_for_low_rate=0,
        )
    with pytest.raises(ValidationError):
        evaluate_adherence_escalation(
            patient_id=_PATIENT_ID,
            occurrences=(),
            policy=policy,
            now=_NOW,
            min_closed_for_low_rate=True,
        )


def test_future_occurrence_excluded_from_streak_and_duplicate_id_rejected() -> None:
    policy = EscalationPolicySpec(consecutive_misses=3, rate_threshold=0.6, rate_window_days=7)

    # Future "taken" record (due_at > now) must NOT reset an active 3-miss streak
    future_taken = ClosedOccurrenceRecord(
        occurrence_id=OccurrenceId(UUID(int=9999)),
        plan_item_id=_PLAN_ITEM_ID,
        due_at=_NOW + timedelta(hours=2),
        closed_at=_NOW + timedelta(hours=2, minutes=10),
        status="taken",
    )
    res = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=(
            _occ(1, "missed", hours_ago=36),
            _occ(2, "skipped", hours_ago=24),
            _occ(3, "missed", hours_ago=12),
            future_taken,
        ),
        policy=policy,
        now=_NOW,
    )
    assert res.consecutive_misses == 3
    assert any(e.reason is EscalationReason.MISS_STREAK for e in res.escalations)

    dup = _occ(1, "missed", hours_ago=12)
    with pytest.raises(ValidationError):
        evaluate_adherence_escalation(
            patient_id=_PATIENT_ID,
            occurrences=(dup, dup),
            policy=policy,
            now=_NOW,
        )


@settings(derandomize=True, deadline=None, max_examples=60)
@given(
    statuses=st.lists(
        st.sampled_from(("taken", "skipped", "missed")),
        min_size=0,
        max_size=20,
    ),
    consecutive_k=st.integers(min_value=2, max_value=6),
)
def test_escalation_invariants_property(
    statuses: list[Literal["taken", "skipped", "missed"]],
    consecutive_k: int,
) -> None:
    policy = EscalationPolicySpec(
        consecutive_misses=consecutive_k,
        rate_threshold=0.7,
        rate_window_days=7,
    )
    occs = tuple(
        _occ(idx + 1, status, hours_ago=(len(statuses) - idx) * 6)
        for idx, status in enumerate(statuses)
    )
    res = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=occs,
        policy=policy,
        now=_NOW,
    )

    assert 0 <= res.consecutive_misses <= len(occs)
    has_miss_streak = any(e.reason is EscalationReason.MISS_STREAK for e in res.escalations)
    assert not (res.send_soft_nudge and has_miss_streak)
    assert res.send_soft_nudge == (res.consecutive_misses == consecutive_k - 1)
    assert has_miss_streak == (res.consecutive_misses >= consecutive_k)

    for esc in res.escalations:
        assert len(esc.dedup_key) <= 128

    if res.closed_in_window == 0:
        assert res.adherence_rate_in_window is None
    else:
        assert res.adherence_rate_in_window is not None
        assert 0.0 <= res.adherence_rate_in_window <= 1.0


def test_low_rate_dedup_key_spans_rate_window_days_and_rotates_next_window() -> None:
    policy = EscalationPolicySpec(consecutive_misses=5, rate_threshold=0.6, rate_window_days=7)
    # 2026-05-14 is (20587 days since 1970-01-01): 20587 % 7 == 0 (start of a 7-day window bucket)
    day0 = datetime(2026, 5, 14, 18, 0, tzinfo=UTC)
    day2 = day0 + timedelta(days=2)
    day6 = day0 + timedelta(days=6)
    next_window_day = day0 + timedelta(days=7)

    def _low_rate_occs(anchor: datetime) -> tuple[ClosedOccurrenceRecord, ...]:
        statuses: tuple[Literal["taken", "missed"], ...] = (
            "taken",
            "missed",
            "missed",
            "taken",
            "missed",
        )
        return tuple(
            ClosedOccurrenceRecord(
                occurrence_id=OccurrenceId(UUID(int=2000 + i)),
                plan_item_id=_PLAN_ITEM_ID,
                due_at=anchor - timedelta(hours=12 * (5 - i)),
                closed_at=anchor - timedelta(hours=12 * (5 - i)) + timedelta(minutes=15),
                status=st_val,
            )
            for i, st_val in enumerate(statuses)
        )

    res_day0 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=_low_rate_occs(day0),
        policy=policy,
        now=day0,
    )
    res_day2 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=_low_rate_occs(day2),
        policy=policy,
        now=day2,
    )
    res_day6 = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=_low_rate_occs(day6),
        policy=policy,
        now=day6,
    )
    res_next = evaluate_adherence_escalation(
        patient_id=_PATIENT_ID,
        occurrences=_low_rate_occs(next_window_day),
        policy=policy,
        now=next_window_day,
    )

    key_day0 = res_day0.escalations[0].dedup_key
    key_day2 = res_day2.escalations[0].dedup_key
    key_day6 = res_day6.escalations[0].dedup_key
    key_next = res_next.escalations[0].dedup_key

    assert key_day0 == key_day2 == key_day6
    assert key_next != key_day0
    assert len(key_day0) <= 128
    assert len(key_next) <= 128
