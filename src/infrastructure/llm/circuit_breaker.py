from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Literal

from application.ports.llm import LlmCircuitOpenError
from domain.errors import ValidationError
from infrastructure.clock import Clock
from infrastructure.logging import get_logger

logger = get_logger(__name__)

DEFAULT_FAILURE_THRESHOLD: int = 3
DEFAULT_RECOVERY_TIMEOUT_SECONDS: float = 60.0

CircuitState = Literal["closed", "open", "half_open"]


class CircuitBreaker:
    def __init__(
        self,
        clock: Clock,
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        recovery_timeout_seconds: float = DEFAULT_RECOVERY_TIMEOUT_SECONDS,
    ) -> None:
        if isinstance(failure_threshold, bool) or failure_threshold < 1:
            raise ValidationError("failure_threshold must be an integer >= 1.")
        if (
            isinstance(recovery_timeout_seconds, bool)
            or not math.isfinite(recovery_timeout_seconds)
            or recovery_timeout_seconds <= 0
        ):
            raise ValidationError("recovery_timeout_seconds must be a finite number > 0.")

        self._clock = clock
        self._failure_threshold = failure_threshold
        self._recovery_timeout = timedelta(seconds=float(recovery_timeout_seconds))
        self._consecutive_failures: int = 0
        self._opened_at: datetime | None = None
        self._half_open_in_flight: bool = False

    @property
    def state(self) -> CircuitState:
        if self._opened_at is None:
            return "closed"
        if self._clock.now() - self._opened_at >= self._recovery_timeout:
            return "half_open"
        return "open"

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    def before_call(self) -> None:
        current = self.state
        if current == "open":
            logger.warning("llm_circuit_open", state=current)
            raise LlmCircuitOpenError("LLM circuit breaker is open.")
        if current == "half_open":
            if self._half_open_in_flight:
                logger.warning("llm_circuit_open", state=current)
                raise LlmCircuitOpenError("LLM circuit breaker half-open probe already in flight.")
            self._half_open_in_flight = True

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None
        self._half_open_in_flight = False

    def record_failure(self) -> None:
        if self._half_open_in_flight:
            self._opened_at = self._clock.now()
            self._half_open_in_flight = False
            self._consecutive_failures = max(
                self._consecutive_failures + 1,
                self._failure_threshold,
            )
            return
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._failure_threshold:
            self._opened_at = self._clock.now()

    def reset(self) -> None:
        self.record_success()


__all__ = [
    "DEFAULT_FAILURE_THRESHOLD",
    "DEFAULT_RECOVERY_TIMEOUT_SECONDS",
    "CircuitBreaker",
    "CircuitState",
]
