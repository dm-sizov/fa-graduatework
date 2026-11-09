from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from domain.errors import DomainError

LlmRole = Literal["L2_faq", "L3_draft", "L4_summary"]


@dataclass(frozen=True, slots=True)
class LlmRequest:
    role: LlmRole
    prompt_version: str
    system_prompt: str
    user_prompt: str
    max_tokens: int = 512
    temperature: float = 0.2


@dataclass(frozen=True, slots=True)
class LlmResponse:
    text: str
    provider: str
    latency_ms: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class LlmError(DomainError):
    default_code = "LLM_ERROR"


class LlmTimeoutError(LlmError):
    default_code = "LLM_TIMEOUT"


class LlmUnavailableError(LlmError):
    default_code = "LLM_UNAVAILABLE"


class LlmCircuitOpenError(LlmError):
    default_code = "LLM_CIRCUIT_OPEN"


class LlmPort(Protocol):
    async def generate(self, request: LlmRequest) -> LlmResponse: ...


__all__ = [
    "LlmCircuitOpenError",
    "LlmError",
    "LlmPort",
    "LlmRequest",
    "LlmResponse",
    "LlmRole",
    "LlmTimeoutError",
    "LlmUnavailableError",
]
