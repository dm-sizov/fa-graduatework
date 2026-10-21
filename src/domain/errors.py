from __future__ import annotations

from collections.abc import Mapping


class DomainError(Exception):
    """Базовое исключение домена и прикладного слоя с кодом ошибки и деталями."""

    default_code: str = "DOMAIN_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code or self.default_code
        self.message = message
        self.details: dict[str, object] = dict(details) if details is not None else {}


class NotFoundError(DomainError):
    default_code = "NOT_FOUND"


class ConflictError(DomainError):
    default_code = "CONFLICT"


class ValidationError(DomainError):
    default_code = "VALIDATION_ERROR"


class ProtocolValidationError(ValidationError):
    default_code = "PROTOCOL_VALIDATION_ERROR"


class UnauthorizedError(DomainError):
    default_code = "UNAUTHORIZED"


class ForbiddenError(DomainError):
    default_code = "FORBIDDEN"


class RateLimitExceededError(DomainError):
    default_code = "RATE_LIMIT_EXCEEDED"


class ConsentRequiredError(DomainError):
    default_code = "CONSENT_REQUIRED"


class InvalidStateTransitionError(DomainError):
    default_code = "INVALID_STATE_TRANSITION"


class FeatureDisabledError(DomainError):
    default_code = "FEATURE_DISABLED"


class GateBlockedError(DomainError):
    default_code = "DEIDENTIFICATION_GATE_BLOCKED"


__all__ = [
    "ConflictError",
    "ConsentRequiredError",
    "DomainError",
    "FeatureDisabledError",
    "ForbiddenError",
    "GateBlockedError",
    "InvalidStateTransitionError",
    "NotFoundError",
    "ProtocolValidationError",
    "RateLimitExceededError",
    "UnauthorizedError",
    "ValidationError",
]
