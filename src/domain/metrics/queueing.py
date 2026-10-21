from __future__ import annotations

import math
from dataclasses import dataclass

from domain.errors import ValidationError


def _require_finite_float(
    v: object,
    *,
    name: str,
    ge: float | None = None,
    gt: float | None = None,
    le: float | None = None,
) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValidationError(f"{name} must be a finite number (bool is not allowed).")
    try:
        val = float(v)
    except OverflowError as exc:
        raise ValidationError(f"{name} overflows finite float range.") from exc
    if not math.isfinite(val):
        raise ValidationError(f"{name} must be finite (NaN/Inf are not allowed).")
    if ge is not None and val < ge:
        raise ValidationError(f"{name} must be >= {ge}.")
    if gt is not None and val <= gt:
        raise ValidationError(f"{name} must be > {gt}.")
    if le is not None and val > le:
        raise ValidationError(f"{name} must be <= {le}.")
    return val


@dataclass(frozen=True, slots=True)
class ErlangCResult:
    servers: int
    arrival_rate: float
    service_rate: float
    utilization: float
    is_stable: bool
    p_wait: float | None
    w_q: float | None
    l_q: float | None
    w: float | None
    l_total: float | None


@dataclass(frozen=True, slots=True)
class QueueingComparison:
    deflection_share: float
    before: ErlangCResult
    after: ErlangCResult
    utilization_delta: float
    w_q_reduction_abs: float | None
    w_q_reduction_pct: float | None
    l_q_reduction_abs: float | None


def calculate_erlang_c(
    *,
    arrival_rate: float,
    service_rate: float,
    servers: int,
) -> ErlangCResult:
    if isinstance(servers, bool) or not isinstance(servers, int) or servers < 1:
        raise ValidationError("servers must be an integer >= 1 (bool is not allowed).")
    lam = _require_finite_float(arrival_rate, name="arrival_rate", ge=0.0)
    mu = _require_finite_float(service_rate, name="service_rate", gt=0.0)

    try:
        a = lam / mu
        rho = a / servers
        inv_mu = 1.0 / mu
    except OverflowError as exc:
        raise ValidationError("Queueing parameters overflow finite float range.") from exc

    if not (math.isfinite(a) and math.isfinite(rho) and math.isfinite(inv_mu)):
        raise ValidationError("Queueing parameters overflow finite float range.")

    if lam == 0.0 or a == 0.0:
        return ErlangCResult(
            servers=servers,
            arrival_rate=lam,
            service_rate=mu,
            utilization=rho,
            is_stable=True,
            p_wait=0.0,
            w_q=0.0,
            l_q=0.0,
            w=inv_mu,
            l_total=a,
        )

    if rho >= 1.0:
        return ErlangCResult(
            servers=servers,
            arrival_rate=lam,
            service_rate=mu,
            utilization=rho,
            is_stable=False,
            p_wait=None,
            w_q=None,
            l_q=None,
            w=None,
            l_total=None,
        )

    log_a = math.log(a)
    log_terms = [k * log_a - math.lgamma(k + 1) for k in range(servers)]
    log_wait = servers * log_a - math.lgamma(servers + 1) - math.log(1.0 - rho)
    max_log = max(log_wait, max(log_terms))
    sum_terms = math.fsum(math.exp(x - max_log) for x in log_terms)
    wait_term = math.exp(log_wait - max_log)

    p_wait = wait_term / (sum_terms + wait_term)
    denom_factor = servers * (1.0 - rho)
    w_q = (p_wait * inv_mu) / denom_factor
    l_q = (p_wait * rho) / (1.0 - rho)
    w = w_q + inv_mu
    l_total = l_q + a

    if not all(math.isfinite(x) for x in (p_wait, w_q, l_q, w, l_total)):
        raise ValidationError("Queueing calculation produced non-finite result.")

    return ErlangCResult(
        servers=servers,
        arrival_rate=lam,
        service_rate=mu,
        utilization=rho,
        is_stable=True,
        p_wait=p_wait,
        w_q=w_q,
        l_q=l_q,
        w=w,
        l_total=l_total,
    )


def compare_remote_deflection(
    *,
    arrival_rate: float,
    service_rate: float,
    servers: int,
    deflection_share: float,
) -> QueueingComparison:
    share = _require_finite_float(deflection_share, name="deflection_share", ge=0.0, le=1.0)
    before = calculate_erlang_c(
        arrival_rate=arrival_rate,
        service_rate=service_rate,
        servers=servers,
    )
    after = calculate_erlang_c(
        arrival_rate=before.arrival_rate * (1.0 - share),
        service_rate=before.service_rate,
        servers=servers,
    )
    utilization_delta = after.utilization - before.utilization
    if not math.isfinite(utilization_delta):
        raise ValidationError("Queueing comparison produced non-finite utilization_delta.")

    if (
        before.is_stable
        and after.is_stable
        and before.w_q is not None
        and after.w_q is not None
        and before.l_q is not None
        and after.l_q is not None
    ):
        w_q_diff = before.w_q - after.w_q
        w_q_reduction_abs: float | None = w_q_diff
        w_q_reduction_pct: float | None = (w_q_diff / before.w_q) if before.w_q > 0.0 else None
        l_q_reduction_abs: float | None = before.l_q - after.l_q
        for metric_val in (w_q_reduction_abs, w_q_reduction_pct, l_q_reduction_abs):
            if metric_val is not None and not math.isfinite(metric_val):
                raise ValidationError("Queueing comparison produced non-finite reduction metric.")
    else:
        w_q_reduction_abs = None
        w_q_reduction_pct = None
        l_q_reduction_abs = None

    return QueueingComparison(
        deflection_share=share,
        before=before,
        after=after,
        utilization_delta=utilization_delta,
        w_q_reduction_abs=w_q_reduction_abs,
        w_q_reduction_pct=w_q_reduction_pct,
        l_q_reduction_abs=l_q_reduction_abs,
    )


__all__ = [
    "ErlangCResult",
    "QueueingComparison",
    "calculate_erlang_c",
    "compare_remote_deflection",
]
