from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from hypothesis import given, settings, strategies as st

from application.metrics.service import get_doctor_overview
from application.uow import UnitOfWorkFactory
from domain.errors import ValidationError
from domain.ids import DoctorId
from domain.metrics import (
    DeliveryLatencySample,
    ResponseTimeSample,
    calculate_erlang_c,
    calculate_overview_metrics,
    compare_remote_deflection,
    compute_adherence_rate,
    compute_avg_first_response_min,
    compute_delivery_within_60s_rate,
    compute_on_time_rate,
    compute_remote_resolution_rate,
)
from infrastructure.clock import MutableClock


def test_metrics_calculator_exact_zero_denom_boundaries_and_validation() -> None:
    base = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)

    assert compute_adherence_rate(taken=8, skipped=1, missed=1) == pytest.approx(0.8)
    assert compute_on_time_rate(taken_on_time=7, total_closed=10) == pytest.approx(0.7)

    # Exact 60.0s boundary is within SLA; 60.001s is outside
    delivery_samples = (
        DeliveryLatencySample(due_at=base, sent_at=base + timedelta(seconds=60.0)),
        DeliveryLatencySample(due_at=base, sent_at=base + timedelta(seconds=60, milliseconds=1)),
    )
    assert compute_delivery_within_60s_rate(delivery_samples) == pytest.approx(0.5)

    assert compute_remote_resolution_rate(
        triage_ok=10,
        triage_watch=5,
        consultations_remote_resolved=3,
        total_resolved_inquiries=20,
    ) == pytest.approx(0.9)

    response_samples = (
        ResponseTimeSample(created_at=base, first_response_at=base + timedelta(minutes=10)),
        ResponseTimeSample(created_at=base, first_response_at=base + timedelta(minutes=20)),
    )
    assert compute_avg_first_response_min(response_samples) == pytest.approx(15.0)

    overview = calculate_overview_metrics(
        taken=8,
        skipped=1,
        missed=1,
        taken_on_time=7,
        delivery_samples=delivery_samples,
        triage_ok=10,
        triage_watch=5,
        consultations_remote_resolved=3,
        total_resolved_inquiries=20,
        response_samples=response_samples,
    )
    assert overview.adherence_rate == pytest.approx(0.8)
    assert overview.on_time_rate == pytest.approx(0.7)
    assert overview.delivery_within_60s_rate == pytest.approx(0.5)
    assert overview.remote_resolution_rate == pytest.approx(0.9)
    assert overview.avg_first_response_min == pytest.approx(15.0)

    # Zero-denominator -> None for every metric
    empty_overview = calculate_overview_metrics(
        taken=0,
        skipped=0,
        missed=0,
        taken_on_time=0,
        delivery_samples=(),
        triage_ok=0,
        triage_watch=0,
        consultations_remote_resolved=0,
        total_resolved_inquiries=0,
        response_samples=(),
    )
    assert empty_overview.adherence_rate is None
    assert empty_overview.on_time_rate is None
    assert empty_overview.delivery_within_60s_rate is None
    assert empty_overview.remote_resolution_rate is None
    assert empty_overview.avg_first_response_min is None

    with pytest.raises(ValidationError):
        compute_adherence_rate(taken=-1, skipped=0, missed=0)
    with pytest.raises(ValidationError):
        compute_adherence_rate(taken=True, skipped=0, missed=0)
    with pytest.raises(ValidationError):
        compute_on_time_rate(taken_on_time=6, total_closed=5)
    with pytest.raises(ValidationError):
        compute_remote_resolution_rate(
            triage_ok=4,
            triage_watch=2,
            consultations_remote_resolved=0,
            total_resolved_inquiries=5,
        )
    with pytest.raises(ValidationError):
        compute_avg_first_response_min(
            (ResponseTimeSample(created_at=base, first_response_at=base - timedelta(seconds=1)),)
        )
    with pytest.raises(ValidationError):
        compute_avg_first_response_min(
            (
                ResponseTimeSample(
                    created_at=datetime(2026, 5, 10, 8, 0),
                    first_response_at=base,
                ),
            )
        )
    with pytest.raises(ValidationError):
        compute_delivery_within_60s_rate(delivery_samples, sla_seconds=0.0)
    with pytest.raises(ValidationError):
        compute_delivery_within_60s_rate(delivery_samples, sla_seconds=True)
    with pytest.raises(ValidationError):
        compute_delivery_within_60s_rate(
            (DeliveryLatencySample(due_at=datetime(2026, 5, 10, 8, 0), sent_at=base),)
        )


def test_erlang_c_exact_large_scale_unstable_and_validation() -> None:
    # M/M/1: c=1, lam=3.0, mu=4.0 -> rho=0.75, P_wait=0.75, W_q=0.75, L_q=2.25
    mm1 = calculate_erlang_c(arrival_rate=3.0, service_rate=4.0, servers=1)
    assert mm1.is_stable is True
    assert mm1.utilization == pytest.approx(0.75)
    assert mm1.p_wait == pytest.approx(0.75)
    assert mm1.w_q == pytest.approx(0.75)
    assert mm1.l_q == pytest.approx(2.25)
    assert mm1.w is not None
    assert mm1.l_total == pytest.approx(3.0 * mm1.w)

    # M/M/2: c=2, lam=6.0, mu=4.0 -> a=1.5, rho=0.75, P_wait = 4.5 / 7.0 = 9/14
    mm2 = calculate_erlang_c(arrival_rate=6.0, service_rate=4.0, servers=2)
    assert mm2.is_stable is True
    assert mm2.p_wait == pytest.approx(9.0 / 14.0)

    # M/M/3: c=3, lam=9.0, mu=4.0 -> a=2.25, rho=0.75
    a3 = 2.25
    wait3 = (a3**3) / (6.0 * 0.25)
    expected_p3 = wait3 / (1.0 + a3 + (a3**2) / 2.0 + wait3)
    mm3 = calculate_erlang_c(arrival_rate=9.0, service_rate=4.0, servers=3)
    assert mm3.is_stable is True
    assert mm3.p_wait == pytest.approx(expected_p3)

    # Large scale c=500, lam=1800, mu=4.0 (rho=0.9) -> no OverflowError
    large = calculate_erlang_c(arrival_rate=1800.0, service_rate=4.0, servers=500)
    assert large.is_stable is True
    assert large.p_wait is not None and 0.0 < large.p_wait < 1.0
    assert large.w_q is not None and math.isfinite(large.w_q)
    assert large.l_q is not None and math.isfinite(large.l_q)
    assert large.l_total is not None and math.isfinite(large.l_total)

    zero = calculate_erlang_c(arrival_rate=0.0, service_rate=4.0, servers=2)
    assert zero.is_stable is True
    assert zero.p_wait == 0.0
    assert zero.w_q == 0.0
    assert zero.w == pytest.approx(0.25)
    assert zero.l_total == 0.0

    # Unstable rho == 1.0 and rho == 1.2
    for lam in (4.0, 4.8):
        unstable = calculate_erlang_c(arrival_rate=lam, service_rate=4.0, servers=1)
        assert unstable.is_stable is False
        assert unstable.p_wait is None
        assert unstable.w_q is None
        assert unstable.l_q is None
        assert unstable.w is None
        assert unstable.l_total is None

    # Unstable before -> stable after deflection
    cmp_unstab = compare_remote_deflection(
        arrival_rate=4.2,
        service_rate=4.0,
        servers=1,
        deflection_share=0.25,
    )
    assert cmp_unstab.before.is_stable is False
    assert cmp_unstab.after.is_stable is True
    assert cmp_unstab.utilization_delta < 0.0
    assert cmp_unstab.w_q_reduction_abs is None
    assert cmp_unstab.w_q_reduction_pct is None
    assert cmp_unstab.l_q_reduction_abs is None

    cmp_stab = compare_remote_deflection(
        arrival_rate=3.0,
        service_rate=4.0,
        servers=1,
        deflection_share=0.25,
    )
    assert cmp_stab.w_q_reduction_abs is not None and cmp_stab.w_q_reduction_abs > 0.0
    assert cmp_stab.w_q_reduction_pct is not None and cmp_stab.w_q_reduction_pct > 0.0
    assert cmp_stab.l_q_reduction_abs is not None and cmp_stab.l_q_reduction_abs > 0.0

    with pytest.raises(ValidationError):
        calculate_erlang_c(arrival_rate=1.0, service_rate=2.0, servers=0)
    with pytest.raises(ValidationError):
        calculate_erlang_c(arrival_rate=1.0, service_rate=2.0, servers=True)
    with pytest.raises(ValidationError):
        calculate_erlang_c(arrival_rate=1.0, service_rate=0.0, servers=1)
    with pytest.raises(ValidationError):
        calculate_erlang_c(arrival_rate=-1.0, service_rate=2.0, servers=1)
    with pytest.raises(ValidationError):
        calculate_erlang_c(arrival_rate=math.nan, service_rate=2.0, servers=1)
    with pytest.raises(ValidationError):
        compare_remote_deflection(
            arrival_rate=3.0,
            service_rate=4.0,
            servers=1,
            deflection_share=1.1,
        )


def test_metrics_and_queueing_overflow_and_validation_regressions() -> None:
    base = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)

    # Load underflow a == 0.0 (1e-300 / 1e200) stays stable with finite zero delays
    underflow_res = calculate_erlang_c(arrival_rate=1e-300, service_rate=1e200, servers=1)
    assert underflow_res.is_stable is True
    assert underflow_res.p_wait == 0.0
    assert underflow_res.w_q == 0.0
    assert underflow_res.l_q == 0.0
    assert underflow_res.w is not None and math.isfinite(underflow_res.w)
    assert underflow_res.l_total is not None and math.isfinite(underflow_res.l_total)

    # Large finite rates must avoid servers * mu overflow (1.5e308 / 1e308, c=2 -> rho=0.75)
    large_rates = calculate_erlang_c(arrival_rate=1.5e308, service_rate=1e308, servers=2)
    assert large_rates.is_stable is True
    assert large_rates.utilization == pytest.approx(0.75)
    assert large_rates.p_wait == pytest.approx(9.0 / 14.0)
    assert large_rates.w_q is not None and math.isfinite(large_rates.w_q)
    assert large_rates.l_q is not None and math.isfinite(large_rates.l_q)
    assert large_rates.w is not None and math.isfinite(large_rates.w)
    assert large_rates.l_total is not None and math.isfinite(large_rates.l_total)

    # Subnormal service_rate causing 1/mu == Inf
    with pytest.raises(ValidationError):
        calculate_erlang_c(arrival_rate=1.0, service_rate=1e-320, servers=1)

    # Extreme overflow must not produce Inf - Inf -> NaN
    with pytest.raises(ValidationError):
        compare_remote_deflection(
            arrival_rate=1e200,
            service_rate=1e-200,
            servers=1,
            deflection_share=0.5,
        )

    with pytest.raises(ValidationError):
        calculate_erlang_c(arrival_rate=10**400, service_rate=1.0, servers=1)
    with pytest.raises(ValidationError):
        compute_delivery_within_60s_rate((), sla_seconds=10**400)

    # taken_on_time > taken is invalid even when <= total_closed
    with pytest.raises(ValidationError):
        calculate_overview_metrics(
            taken=2,
            skipped=3,
            missed=3,
            taken_on_time=5,
            delivery_samples=(),
            triage_ok=0,
            triage_watch=0,
            consultations_remote_resolved=0,
            total_resolved_inquiries=0,
            response_samples=(),
        )

    with pytest.raises(ValidationError):
        compute_delivery_within_60s_rate(
            (DeliveryLatencySample(due_at=base, sent_at=base - timedelta(seconds=5)),)
        )


@settings(derandomize=True, deadline=None, max_examples=80)
@given(
    servers=st.integers(min_value=1, max_value=50),
    mu=st.floats(min_value=0.5, max_value=20.0, allow_nan=False, allow_infinity=False),
    rho=st.floats(min_value=0.01, max_value=0.98, allow_nan=False, allow_infinity=False),
    alpha=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_erlang_c_and_deflection_invariants_property(
    servers: int,
    mu: float,
    rho: float,
    alpha: float,
) -> None:
    lam = rho * servers * mu
    cmp = compare_remote_deflection(
        arrival_rate=lam,
        service_rate=mu,
        servers=servers,
        deflection_share=alpha,
    )
    before = cmp.before
    after = cmp.after

    assert before.is_stable is True
    assert after.is_stable is True
    assert before.p_wait is not None and 0.0 <= before.p_wait <= 1.0
    assert before.w_q is not None and before.w_q >= 0.0
    assert before.w is not None and before.l_total is not None
    assert before.l_q is not None
    assert after.w_q is not None and after.l_q is not None

    # Little's Law: L = lambda * W
    assert abs(before.l_total - lam * before.w) <= 1e-6 * max(1.0, before.l_total)

    # Monotonicity under deflection
    assert after.utilization <= before.utilization + 1e-12
    assert after.w_q <= before.w_q + 1e-12
    assert after.l_q <= before.l_q + 1e-12


async def test_def024_doctor_overview_remote_resolution_excludes_triage_ok() -> None:

    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    clock = MutableClock(now)
    doc_id = DoctorId(uuid4())

    class _OverviewSession:
        def __init__(self, execute_batches: list[list[object]]) -> None:
            self._batches = list(execute_batches)

        async def execute(self, stmt: object) -> SimpleNamespace:
            del stmt
            rows = self._batches.pop(0) if self._batches else []
            return SimpleNamespace(all=lambda: rows)

        async def scalar(self, stmt: object) -> object:
            del stmt
            return 0

    class _OverviewUoW:
        def __init__(self, session: _OverviewSession) -> None:
            self.session = session

        async def __aenter__(self) -> _OverviewUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

    # 1 closed remote_resolved + 1 closed visit_required -> 0.5 (never inflated by triage_ok)
    cons_rows: list[object] = [
        ("closed", "remote_resolved", now - timedelta(hours=2), now - timedelta(hours=1), now),
        ("closed", "visit_required", now - timedelta(hours=2), now - timedelta(hours=1), now),
        ("queued", None, now - timedelta(minutes=30), None, now + timedelta(hours=3)),
    ]
    sess = _OverviewSession([[], cons_rows, []])
    report = await get_doctor_overview(
        cast(UnitOfWorkFactory, lambda: _OverviewUoW(sess)),
        clock,
        doctor_id=doc_id,
        days=30,
    )
    assert report.overview.remote_resolution_rate == pytest.approx(0.5)

    # Zero closed consultations -> remote_resolution_rate is None
    empty_sess = _OverviewSession([[], [], []])
    empty_report = await get_doctor_overview(
        cast(UnitOfWorkFactory, lambda: _OverviewUoW(empty_sess)),
        clock,
        doctor_id=doc_id,
        days=30,
    )
    assert empty_report.overview.remote_resolution_rate is None
