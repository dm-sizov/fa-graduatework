from __future__ import annotations

from application.llm.artifacts import (
    L3_DRAFT_PROMPT_VERSION,
    L4_SUMMARY_PROMPT_VERSION,
    LlmArtifactQueuedResult,
    LlmArtifactRecord,
    get_llm_artifact,
    request_consultation_draft,
    request_patient_summary,
)
from application.llm.deidentification import (
    DeidentificationGate,
    DeidentifiedPayload,
    GateBlockedError,
    GateInvocationResult,
    RelativeDayContext,
    RelativeDayMetric,
    RelativeDayTriage,
    build_relative_day_context,
    render_deterministic_summary,
    render_relative_day_context,
)
from application.llm.prompts import (
    L2_FAQ_PROMPT_VERSION,
    PromptTemplate,
    load_prompt,
)
from application.llm.service import (
    L2FaqRephraseResult,
    LlmArtifactProcessResult,
    LlmHelperService,
    mark_artifact_timed_out,
    process_llm_artifact,
    rephrase_faq_l2,
)

__all__ = [
    "L2_FAQ_PROMPT_VERSION",
    "L3_DRAFT_PROMPT_VERSION",
    "L4_SUMMARY_PROMPT_VERSION",
    "DeidentificationGate",
    "DeidentifiedPayload",
    "GateBlockedError",
    "GateInvocationResult",
    "L2FaqRephraseResult",
    "LlmArtifactProcessResult",
    "LlmArtifactQueuedResult",
    "LlmArtifactRecord",
    "LlmHelperService",
    "PromptTemplate",
    "RelativeDayContext",
    "RelativeDayMetric",
    "RelativeDayTriage",
    "build_relative_day_context",
    "get_llm_artifact",
    "load_prompt",
    "mark_artifact_timed_out",
    "process_llm_artifact",
    "render_deterministic_summary",
    "render_relative_day_context",
    "rephrase_faq_l2",
    "request_consultation_draft",
    "request_patient_summary",
]
