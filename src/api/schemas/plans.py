from __future__ import annotations

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from api.schemas.common import ApiResponse, StrictRequest
from domain.protocol.schema import (
    CheckinDefSpec,
    EducationalCardSpec,
    FaqItemSpec,
    MetricDefSpec,
    PlanItemKind,
    PlanItemSpec,
    ProtocolSpec,
    TriageLevel,
    TriageRuleSpec,
)

PlanStatus = Literal["active", "paused", "completed"]


class ProtocolTemplateSummary(ApiResponse):
    id: UUID
    slug: str
    title: str
    specialty: str
    version: str
    is_system: bool
    is_illustrative: bool
    created_at: datetime


class ProtocolTemplateListResponse(ApiResponse):
    items: list[ProtocolTemplateSummary]


class ProtocolTemplateDetail(ProtocolTemplateSummary):
    body: ProtocolSpec


class PlanSummaryResponse(ApiResponse):
    id: UUID
    status: PlanStatus
    template_id: UUID | None = None
    current_version_id: UUID | None = None
    current_version_number: int | None = None
    created_at: datetime
    updated_at: datetime


class CreatePlanVersionRequest(StrictRequest):
    template_id: UUID | None = None
    change_note: str = Field(default="", max_length=1000)
    items: list[PlanItemSpec] = Field(min_length=1)
    checkins: list[CheckinDefSpec] = Field(default_factory=list)
    metrics: list[MetricDefSpec] = Field(default_factory=list)
    triage_rules: list[TriageRuleSpec] = Field(default_factory=list)
    triage_default_level: TriageLevel = TriageLevel.OK
    faq: list[FaqItemSpec] = Field(default_factory=list)
    educational_cards: list[EducationalCardSpec] = Field(default_factory=list)
    red_flag_keywords: list[str] = Field(default_factory=list)

    def to_protocol_spec(self) -> ProtocolSpec:
        """Преобразует запрос врача в валидированный доменный ProtocolSpec."""
        return ProtocolSpec(
            slug="custom_plan",
            version="1.0.0",
            title="Индивидуальный план лечения",
            specialty="custom",
            is_illustrative=True,
            disclaimer="Индивидуальный план, настроенный врачом.",
            plan_items=tuple(self.items),
            checkins=tuple(self.checkins),
            metrics=tuple(self.metrics),
            triage_default_level=self.triage_default_level,
            triage_rules=tuple(self.triage_rules),
            red_flag_keywords=tuple(self.red_flag_keywords),
            faq=tuple(self.faq),
            educational_cards=tuple(self.educational_cards),
        )

    @model_validator(mode="after")
    def _validate_protocol_invariants(self) -> Self:
        self.to_protocol_spec()
        return self


class CreatePlanVersionResponse(ApiResponse):
    plan_id: UUID
    plan_version_id: UUID
    version_number: int
    cancelled_occurrences: int


class PlanItemResponse(ApiResponse):
    id: UUID
    kind: PlanItemKind
    title: str
    instructions: str
    schedule: dict[str, object]
    window_minutes: int
    remind_policy: dict[str, object]
    escalation_policy: dict[str, object]


class CheckinDefResponse(ApiResponse):
    id: UUID
    slug: str
    title: str
    schedule: dict[str, object]
    questions: list[dict[str, object]]


class MetricDefResponse(ApiResponse):
    id: UUID
    key: str
    title: str
    unit: str
    min_value: float
    max_value: float
    schedule: dict[str, object] | None = None


class TriageRuleResponse(ApiResponse):
    id: UUID
    rule_code: str
    priority: int
    condition: dict[str, object]
    level: TriageLevel
    message_key: str
    is_red_flag: bool


class PlanVersionDetail(ApiResponse):
    id: UUID
    plan_id: UUID
    number: int
    author_doctor_id: UUID
    change_note: str
    triage_default_level: TriageLevel
    items: list[PlanItemResponse]
    checkins: list[CheckinDefResponse]
    metrics: list[MetricDefResponse]
    triage_rules: list[TriageRuleResponse]
    faq: list[dict[str, object]]
    educational_cards: list[dict[str, object]]
    red_flag_keywords: list[str]
    created_at: datetime


class PlanVersionListResponse(ApiResponse):
    items: list[PlanVersionDetail]


class PlanPauseRequest(StrictRequest):
    paused: bool

    @field_validator("paused", mode="before")
    @classmethod
    def _validate_strict_bool(cls, v: object) -> bool:
        if not isinstance(v, bool):
            raise ValueError("paused must be a boolean.")
        return v


class PlanPauseResponse(ApiResponse):
    status: Literal["active", "paused"]


class PlanCompleteResponse(ApiResponse):
    status: Literal["completed"] = "completed"
    cancelled_occurrences: int


__all__ = [
    "CheckinDefResponse",
    "CreatePlanVersionRequest",
    "CreatePlanVersionResponse",
    "MetricDefResponse",
    "PlanCompleteResponse",
    "PlanItemResponse",
    "PlanPauseRequest",
    "PlanPauseResponse",
    "PlanStatus",
    "PlanSummaryResponse",
    "PlanVersionDetail",
    "PlanVersionListResponse",
    "ProtocolTemplateDetail",
    "ProtocolTemplateListResponse",
    "ProtocolTemplateSummary",
    "TriageRuleResponse",
]
