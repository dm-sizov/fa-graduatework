from __future__ import annotations

import math
import time

import httpx

from application.ports.llm import (
    LlmRequest,
    LlmResponse,
    LlmTimeoutError,
    LlmUnavailableError,
)
from domain.errors import ValidationError
from infrastructure.clock import Clock
from infrastructure.llm.circuit_breaker import CircuitBreaker
from infrastructure.logging import get_logger

logger = get_logger(__name__)

DEFAULT_YANDEX_GPT_ENDPOINT: str = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"
MAX_TRANSIENT_RETRIES: int = 1


def _parse_int_opt(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def _parse_completion_response(resp: httpx.Response) -> tuple[str, int | None, int | None] | None:
    try:
        data: object = resp.json()
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    result = data.get("result")
    if not isinstance(result, dict):
        return None
    alternatives = result.get("alternatives")
    if not isinstance(alternatives, list) or not alternatives:
        return None
    first = alternatives[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return None

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    usage = result.get("usage")
    if isinstance(usage, dict):
        prompt_tokens = _parse_int_opt(usage.get("inputTextTokens"))
        completion_tokens = _parse_int_opt(usage.get("completionTokens"))
    return text, prompt_tokens, completion_tokens


class YandexGptAdapter:
    def __init__(
        self,
        *,
        api_key: str,
        folder_id: str,
        clock: Clock,
        model_uri: str = "",
        timeout_seconds: float = 15.0,
        max_retries: int = MAX_TRANSIENT_RETRIES,
        endpoint: str = DEFAULT_YANDEX_GPT_ENDPOINT,
        circuit_breaker: CircuitBreaker | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise ValidationError("YandexGPT api_key is required.")
        cleaned_folder = folder_id.strip()
        resolved_uri = model_uri.strip() or (
            f"gpt://{cleaned_folder}/yandexgpt-lite/latest" if cleaned_folder else ""
        )
        if not resolved_uri:
            raise ValidationError("YandexGPT folder_id or model_uri is required.")
        if (
            isinstance(timeout_seconds, bool)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValidationError("timeout_seconds must be a finite number > 0.")
        if isinstance(max_retries, bool) or max_retries not in (0, 1):
            raise ValidationError("max_retries must be 0 or 1.")

        self._api_key = cleaned_key
        self._folder_id = cleaned_folder
        self._model_uri = resolved_uri
        self._timeout_seconds = float(timeout_seconds)
        self._max_retries = max_retries
        self._endpoint = endpoint
        self._breaker = circuit_breaker if circuit_breaker is not None else CircuitBreaker(clock)
        self._owns_client = client is None
        self._client = (
            client
            if client is not None
            else httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds))
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _log_retry(
        self,
        request: LlmRequest,
        attempt: int,
        *,
        error_type: str | None = None,
        status_code: int | None = None,
    ) -> None:
        fields: dict[str, object] = {
            "provider": "yandex_gpt",
            "role": request.role,
            "prompt_version": request.prompt_version,
            "attempt": attempt,
        }
        if error_type is not None:
            fields["error_type"] = error_type
        if status_code is not None:
            fields["status_code"] = status_code
        logger.warning("llm_provider_retry", **fields)

    def _fail(
        self,
        request: LlmRequest,
        *,
        error_type: str | None = None,
        status_code: int | None = None,
    ) -> None:
        self._breaker.record_failure()
        fields: dict[str, object] = {
            "provider": "yandex_gpt",
            "role": request.role,
            "prompt_version": request.prompt_version,
        }
        if error_type is not None:
            fields["error_type"] = error_type
        if status_code is not None:
            fields["status_code"] = status_code
        logger.warning("llm_provider_failed", **fields)

    async def generate(self, request: LlmRequest) -> LlmResponse:
        self._breaker.before_call()
        headers: dict[str, str] = {
            "Authorization": f"Api-Key {self._api_key}",
            "Content-Type": "application/json",
            "x-data-logging-enabled": "false",
        }
        if self._folder_id:
            headers["x-folder-id"] = self._folder_id
        body: dict[str, object] = {
            "modelUri": self._model_uri,
            "completionOptions": {
                "stream": False,
                "temperature": request.temperature,
                "maxTokens": str(request.max_tokens),
            },
            "messages": [
                {"role": "system", "text": request.system_prompt},
                {"role": "user", "text": request.user_prompt},
            ],
        }

        recorded = False
        started = time.monotonic()
        deadline = started + self._timeout_seconds
        try:
            for attempt in range(self._max_retries + 1):
                remaining = min(self._timeout_seconds, deadline - time.monotonic())
                if remaining <= 0:
                    self._fail(request, error_type="timeout")
                    recorded = True
                    raise LlmTimeoutError("YandexGPT request timed out.")

                try:
                    resp = await self._client.post(
                        self._endpoint,
                        headers=headers,
                        json=body,
                        timeout=remaining,
                    )
                except httpx.TimeoutException:
                    if attempt < self._max_retries and deadline - time.monotonic() > 0:
                        self._log_retry(request, attempt + 1, error_type="timeout")
                        continue
                    self._fail(request, error_type="timeout")
                    recorded = True
                    raise LlmTimeoutError("YandexGPT request timed out.") from None
                except httpx.TransportError:
                    if attempt < self._max_retries and deadline - time.monotonic() > 0:
                        self._log_retry(request, attempt + 1, error_type="transport_error")
                        continue
                    self._fail(request, error_type="transport_error")
                    recorded = True
                    raise LlmUnavailableError("YandexGPT transport error.") from None
                except httpx.HTTPError:
                    self._fail(request, error_type="http_error")
                    recorded = True
                    raise LlmUnavailableError("YandexGPT HTTP client error.") from None

                if resp.status_code == 429 or resp.status_code >= 500:
                    if attempt < self._max_retries and deadline - time.monotonic() > 0:
                        self._log_retry(request, attempt + 1, status_code=resp.status_code)
                        continue
                    self._fail(request, status_code=resp.status_code)
                    recorded = True
                    raise LlmUnavailableError(
                        f"YandexGPT transient HTTP error ({resp.status_code})."
                    )

                if resp.status_code >= 400:
                    self._fail(request, status_code=resp.status_code)
                    recorded = True
                    raise LlmUnavailableError(f"YandexGPT HTTP error ({resp.status_code}).")

                parsed = _parse_completion_response(resp)
                if parsed is None:
                    self._fail(request, error_type="malformed_response")
                    recorded = True
                    raise LlmUnavailableError("YandexGPT returned malformed payload.")

                text, prompt_tokens, completion_tokens = parsed
                latency_ms = max(0, int((time.monotonic() - started) * 1000))
                self._breaker.record_success()
                recorded = True
                logger.info(
                    "llm_provider_success",
                    provider="yandex_gpt",
                    role=request.role,
                    prompt_version=request.prompt_version,
                    latency_ms=latency_ms,
                )
                return LlmResponse(
                    text=text,
                    provider="yandex_gpt",
                    latency_ms=latency_ms,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )

            self._fail(request, error_type="retries_exhausted")
            recorded = True
            raise LlmUnavailableError("YandexGPT request exhausted retries.")
        except BaseException:
            if not recorded:
                self._breaker.record_failure()
            raise


__all__ = [
    "DEFAULT_YANDEX_GPT_ENDPOINT",
    "MAX_TRANSIENT_RETRIES",
    "YandexGptAdapter",
]
