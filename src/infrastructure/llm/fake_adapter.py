from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from application.ports.llm import (
    LlmCircuitOpenError,
    LlmRequest,
    LlmResponse,
    LlmRole,
    LlmTimeoutError,
    LlmUnavailableError,
)
from infrastructure.llm.circuit_breaker import CircuitBreaker

FakeLlmMode = Literal[
    "ok",
    "inject_dose",
    "inject_drug",
    "inject_imperative",
    "timeout",
    "unavailable",
    "circuit_open",
]

_DEFAULT_L3_DRAFT = (
    "Здравствуйте! Спасибо, что написали. Учту ваше сообщение при дальнейшем наблюдении "
    "по плану лечения. Продолжайте отмечать приёмы и показатели в боте. "
    "Если самочувствие ухудшится, обратитесь к врачу очно."
)

_L4_MAX_SUMMARY_LEN = 950


def _ensure_sentence_end(text: str) -> str:
    cleaned = text.strip().rstrip(";,:")
    if not cleaned:
        return ""
    return cleaned if cleaned[-1] in ".!?" else f"{cleaned}."


def _fit_bullet(line: str, budget: int) -> str | None:
    cleaned = line.strip()
    if cleaned.startswith("- "):
        cleaned = cleaned[2:].strip()
    if not cleaned:
        return None
    full = f"- {_ensure_sentence_end(cleaned)}"
    if len(full) <= budget:
        return full

    if ": " in cleaned:
        prefix, rest = cleaned.split(": ", 1)
        body = rest.rstrip(".")
        for sep in ("; ", ", "):
            if sep not in body:
                continue
            kept: list[str] = []
            for part in body.split(sep):
                part_clean = part.strip()
                if not part_clean:
                    continue
                candidate = f"- {prefix}: {sep.join([*kept, part_clean])}."
                if len(candidate) <= budget:
                    kept.append(part_clean)
                else:
                    break
            if kept:
                return f"- {prefix}: {sep.join(kept)}."

    sentences = [s.strip() for s in cleaned.split(". ") if s.strip()]
    if len(sentences) > 1:
        kept_s: list[str] = []
        for sent in sentences:
            candidate = f"- {_ensure_sentence_end('. '.join([*kept_s, sent.rstrip('.')]))}"
            if len(candidate) <= budget:
                kept_s.append(sent.rstrip("."))
            else:
                break
        if kept_s:
            return f"- {_ensure_sentence_end('. '.join(kept_s))}"
    return None


def _render_l4_summary(user_prompt: str, limit: int = _L4_MAX_SUMMARY_LEN) -> str:
    raw_lines = [ln.strip() for ln in user_prompt.splitlines() if ln.strip()]
    bullets: list[str] = []
    used = 0
    total = min(len(raw_lines), 6)
    for idx, line in enumerate(raw_lines[:total]):
        remaining_slots = total - idx
        sep_cost = 1 if bullets else 0
        remaining_total = limit - used - sep_cost
        if remaining_total < 16:
            break
        full_candidate = f"- {_ensure_sentence_end(line.removeprefix('- ').strip())}"
        if len(full_candidate) <= remaining_total and (
            remaining_slots == 1 or len(full_candidate) <= remaining_total // remaining_slots + 120
        ):
            bullet: str | None = full_candidate
        else:
            slot_budget = max(remaining_total // remaining_slots, min(remaining_total, 180))
            bullet = _fit_bullet(line, min(remaining_total, slot_budget))
        if bullet is None:
            continue
        bullets.append(bullet)
        used += sep_cost + len(bullet)
    if bullets:
        return "\n".join(bullets)
    return "- Сводка по данным наблюдения подготовлена без дополнительных сведений."


class FakeLlmAdapter:
    def __init__(
        self,
        *,
        mode: FakeLlmMode = "ok",
        canned_responses: Mapping[LlmRole, str] | None = None,
        latency_ms: int = 5,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self.mode: FakeLlmMode = mode
        self.requests: list[LlmRequest] = []
        self._canned: dict[LlmRole, str] = (
            dict(canned_responses) if canned_responses is not None else {}
        )
        self._latency_ms = latency_ms
        self._breaker = circuit_breaker

    async def generate(self, request: LlmRequest) -> LlmResponse:
        if self._breaker is not None:
            self._breaker.before_call()

        recorded = False
        try:
            self.requests.append(request)

            if self.mode == "timeout":
                raise LlmTimeoutError("Simulated LLM timeout.")
            if self.mode == "unavailable":
                raise LlmUnavailableError("Simulated LLM unavailable.")
            if self.mode == "circuit_open":
                raise LlmCircuitOpenError("Simulated LLM circuit open.")

            text = self._render_text(request)
            if self._breaker is not None:
                self._breaker.record_success()
            recorded = True

            return LlmResponse(
                text=text,
                provider="fake",
                latency_ms=self._latency_ms,
                prompt_tokens=len(request.user_prompt.split()),
                completion_tokens=len(text.split()),
            )
        except BaseException:
            if self._breaker is not None and not recorded:
                self._breaker.record_failure()
            raise

    def _render_text(self, request: LlmRequest) -> str:
        if self.mode == "inject_dose":
            return "Рекомендуется дополнительно принять 500 мг препарата 2 раза в день."
        if self.mode == "inject_drug":
            return "Для облегчения состояния можно добавить ибупрофен по необходимости."
        if self.mode == "inject_imperative":
            return "Увеличьте дозу и отмените препарат до следующего визита."
        if request.role in self._canned:
            return self._canned[request.role]
        if request.role == "L2_faq":
            return f"Простыми словами: {request.user_prompt.strip()}"
        if request.role == "L3_draft":
            return _DEFAULT_L3_DRAFT
        return _render_l4_summary(request.user_prompt, _L4_MAX_SUMMARY_LEN)


__all__ = ["FakeLlmAdapter", "FakeLlmMode"]
