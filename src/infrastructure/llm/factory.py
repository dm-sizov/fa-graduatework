from __future__ import annotations

from application.ports.llm import LlmPort, LlmRequest, LlmResponse, LlmUnavailableError
from domain.errors import ValidationError
from infrastructure.clock import Clock
from infrastructure.config import Settings
from infrastructure.llm.circuit_breaker import CircuitBreaker
from infrastructure.llm.fake_adapter import FakeLlmAdapter
from infrastructure.llm.yandex_gpt import YandexGptAdapter
from infrastructure.logging import get_logger

logger = get_logger(__name__)


class _UnavailableLlmAdapter:
    def __init__(self, reason: str) -> None:
        self._reason = reason

    async def generate(self, request: LlmRequest) -> LlmResponse:
        raise LlmUnavailableError(self._reason)


def create_llm_adapter(
    settings: Settings,
    clock: Clock,
    *,
    circuit_breaker: CircuitBreaker | None = None,
) -> LlmPort:
    provider: str = settings.llm_provider
    if provider == "fake":
        return FakeLlmAdapter(circuit_breaker=circuit_breaker)
    if provider == "yandex_gpt":
        api_key = settings.yandex_gpt_api_key.get_secret_value().strip()
        folder_id = settings.yandex_gpt_folder_id.strip()
        if not api_key or not folder_id:
            logger.warning("llm_provider_misconfigured", provider=provider)
            return _UnavailableLlmAdapter("YandexGPT credentials are not configured.")
        return YandexGptAdapter(
            api_key=api_key,
            folder_id=folder_id,
            model_uri=settings.yandex_gpt_model_uri,
            clock=clock,
            timeout_seconds=settings.llm_timeout_seconds,
            circuit_breaker=circuit_breaker,
        )
    raise ValidationError(f"Unsupported LLM provider: {provider}")


__all__ = ["create_llm_adapter"]
