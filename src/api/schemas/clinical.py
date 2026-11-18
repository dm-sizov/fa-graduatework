from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator

from api.schemas.common import ApiResponse, CursorPage, StrictRequest
from domain.protocol.schema import TriageLevel

ConsultationStatus = Literal["queued", "in_progress", "answered", "closed"]
ConsultationSourceLiteral = Literal["triage", "button", "faq_fallback", "dose_question"]
ConsultationOutcomeLiteral = Literal["remote_resolved", "plan_changed", "visit_required"]
MessageAuthor = Literal["patient", "doctor", "system"]
AllowedAttachmentMime = Literal["image/jpeg", "image/png", "image/webp"]
EscalationReasonLiteral = Literal[
    "miss_streak", "low_rate", "red_flag", "unreachable", "sla", "delivery_dead"
]
EscalationStatusLiteral = Literal["open", "ack", "closed"]
LlmArtifactRole = Literal["L3_draft", "L4_summary"]
LlmArtifactStatus = Literal["pending", "ready", "failed", "blocked_by_gate", "validator_fallback"]


class LlmArtifactQueuedResponse(ApiResponse):
    artifact_id: UUID
    status: Literal["pending"] = "pending"


class LlmArtifactResponse(ApiResponse):
    id: UUID
    role: LlmArtifactRole
    status: LlmArtifactStatus
    content: str | None = None
    prompt_version: str
    provider: str
    validator_passed: bool | None = None
    created_at: datetime


class ConsultationAttachmentMeta(ApiResponse):
    id: UUID
    mime_type: AllowedAttachmentMime
    size_bytes: int
    created_at: datetime


class ConsultationMessageResponse(ApiResponse):
    id: UUID
    consultation_id: UUID
    author: MessageAuthor
    body: str
    attachments: list[ConsultationAttachmentMeta] = Field(default_factory=list)
    created_at: datetime


class ConsultationSummary(ApiResponse):
    id: UUID
    patient_id: UUID
    patient_display_name: str | None = None
    status: ConsultationStatus
    source: ConsultationSourceLiteral
    triage_session_id: UUID | None = None
    outcome: ConsultationOutcomeLiteral | None = None
    first_response_at: datetime | None = None
    sla_deadline_at: datetime | None = None
    created_at: datetime
    closed_at: datetime | None = None


class ConsultationListResponse(CursorPage[ConsultationSummary]):
    pass


class ConsultationDetailResponse(ApiResponse):
    consultation: ConsultationSummary
    messages: list[ConsultationMessageResponse]
    latest_draft: LlmArtifactResponse | None = None


class CreateConsultationMessageRequest(StrictRequest):
    body: str = Field(min_length=1, max_length=4000)

    @field_validator("body")
    @classmethod
    def _validate_non_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Message body must not be blank.")
        return v


class CreateConsultationMessageResponse(ApiResponse):
    message: ConsultationMessageResponse


class CloseConsultationRequest(StrictRequest):
    outcome: ConsultationOutcomeLiteral
    closing_note: str | None = Field(default=None, max_length=4000)


class CloseConsultationResponse(ApiResponse):
    consultation: ConsultationSummary


class CreateDoctorConsultationRequest(StrictRequest):
    body: str | None = Field(default=None, max_length=4000)
    escalation_id: UUID | None = None

    @field_validator("body")
    @classmethod
    def _validate_body(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("Message body must not be blank.")
        return v


class CreateConsultationResponse(ApiResponse):
    consultation: ConsultationSummary


class EscalationDetail(ApiResponse):
    id: UUID
    patient_id: UUID
    patient_display_name: str | None = None
    reason: EscalationReasonLiteral
    level: TriageLevel
    context: dict[str, object]
    status: EscalationStatusLiteral
    created_at: datetime
    acked_at: datetime | None = None
    closed_at: datetime | None = None
    linked_consultation_id: UUID | None = None


class EscalationListResponse(CursorPage[EscalationDetail]):
    pass


class EscalationActionResponse(ApiResponse):
    escalation: EscalationDetail


class DailyAdherencePointResponse(ApiResponse):
    date: str
    taken: int
    skipped: int
    missed: int
    adherence_rate: float | None = None


class MetricsOverviewResponse(ApiResponse):
    adherence_rate: float | None = None
    on_time_rate: float | None = None
    delivery_within_60s_rate: float | None = None
    remote_resolution_rate: float | None = None
    avg_first_response_min: float | None = None
    open_escalations: int = 0
    open_consultations: int = 0
    escalations_by_reason: dict[str, int] = Field(default_factory=dict)
    daily_series: list[DailyAdherencePointResponse] = Field(default_factory=list)


__all__ = [
    "AllowedAttachmentMime",
    "CloseConsultationRequest",
    "CloseConsultationResponse",
    "ConsultationAttachmentMeta",
    "ConsultationDetailResponse",
    "ConsultationListResponse",
    "ConsultationMessageResponse",
    "ConsultationOutcomeLiteral",
    "ConsultationSourceLiteral",
    "ConsultationStatus",
    "CreateConsultationMessageRequest",
    "CreateConsultationMessageResponse",
    "CreateConsultationResponse",
    "CreateDoctorConsultationRequest",
    "DailyAdherencePointResponse",
    "EscalationActionResponse",
    "EscalationDetail",
    "EscalationListResponse",
    "EscalationReasonLiteral",
    "EscalationStatusLiteral",
    "LlmArtifactQueuedResponse",
    "LlmArtifactResponse",
    "LlmArtifactRole",
    "LlmArtifactStatus",
    "MessageAuthor",
    "MetricsOverviewResponse",
]
