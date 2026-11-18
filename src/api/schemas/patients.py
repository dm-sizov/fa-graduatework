from __future__ import annotations

import re
from datetime import datetime
from typing import Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator

from api.schemas.clinical import EscalationDetail
from api.schemas.common import ApiResponse, CursorPage, StrictRequest
from api.schemas.plans import MetricDefResponse, PlanSummaryResponse
from domain.protocol.schema import TriageLevel

PatientStatus = Literal["invited", "active", "paused", "unreachable", "withdrawn"]
TriageTrigger = Literal["checkin", "button", "metric", "free_text"]
MetricSource = Literal["telegram", "checkin", "simulator"]

_HHMM_RE: re.Pattern[str] = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class QuietHoursSchema(StrictRequest):
    start: str
    end: str

    @field_validator("start", "end")
    @classmethod
    def _validate_hhmm(cls, v: str) -> str:
        if _HHMM_RE.fullmatch(v) is None:
            raise ValueError("Time must use HH:MM 24-hour format.")
        return v

    @model_validator(mode="after")
    def _validate_not_equal(self) -> Self:
        if self.start == self.end:
            raise ValueError("Quiet hours start and end must not be equal.")
        return self


class PatientSummary(ApiResponse):
    id: UUID
    pseudo_id: UUID
    display_name: str
    timezone: str
    status: PatientStatus
    quiet_hours: QuietHoursSchema | None = None
    show_medication_names: bool
    telegram_connected: bool = False
    adherence_7d: float | None = None
    open_escalations: int = 0
    open_consultations: int = 0
    created_at: datetime


class PatientListResponse(CursorPage[PatientSummary]):
    pass


class CreatePatientRequest(StrictRequest):
    display_name: str = Field(min_length=1, max_length=120)
    timezone: str = Field(default="Europe/Moscow", max_length=64)
    template_id: UUID | None = None
    quiet_hours: QuietHoursSchema | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("display_name must not be blank.")
        return v

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, v: str) -> str:
        clean = v.strip()
        if not clean:
            raise ValueError("timezone must not be blank.")
        try:
            ZoneInfo(clean)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Invalid IANA timezone: {clean!r}.") from exc
        return clean


class CreatePatientResponse(ApiResponse):
    patient: PatientSummary
    invite_url: str | None = None
    plan: PlanSummaryResponse | None = None


class UpdatePatientRequest(StrictRequest):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    timezone: str | None = Field(default=None, max_length=64)
    quiet_hours: QuietHoursSchema | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("display_name must not be blank.")
        return v

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        clean = v.strip()
        if not clean:
            raise ValueError("timezone must not be blank.")
        try:
            ZoneInfo(clean)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Invalid IANA timezone: {clean!r}.") from exc
        return clean

    @model_validator(mode="after")
    def _validate_patch_fields(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        if "display_name" in self.model_fields_set and self.display_name is None:
            raise ValueError("display_name must not be null.")
        if "timezone" in self.model_fields_set and self.timezone is None:
            raise ValueError("timezone must not be null.")
        return self


class InviteResponse(ApiResponse):
    invite_url: str
    expires_at: datetime


class AdherenceSummaryResponse(ApiResponse):
    period_days: int
    taken: int
    skipped: int
    missed: int
    adherence_rate: float | None = None


class CheckinAnswerItemResponse(ApiResponse):
    question_id: str
    question_text: str
    answer_label: str


class CheckinBriefResponse(ApiResponse):
    id: UUID
    checkin_def_id: UUID
    checkin_title: str = ""
    submitted_at: datetime
    answer_count: int
    answers: list[CheckinAnswerItemResponse] = Field(default_factory=list)


class DoseLogEntryResponse(ApiResponse):
    id: UUID
    plan_item_title: str
    due_at: datetime
    status: Literal["scheduled", "sent", "taken", "skipped", "snoozed", "missed", "cancelled"]
    snooze_count: int = 0
    closed_at: datetime | None = None
    skip_reason: str | None = None


class MetricEntryResponse(ApiResponse):
    id: UUID
    metric_def_id: UUID | None = None
    metric_key: str
    value: float
    measured_at: datetime
    source: MetricSource


class TriageSessionDetail(ApiResponse):
    id: UUID
    patient_id: UUID
    plan_version_id: UUID | None = None
    trigger: TriageTrigger
    inputs: dict[str, object]
    level: TriageLevel
    rule_ids: list[str]
    reason: str
    message_key: str
    created_at: datetime


class TriageListResponse(CursorPage[TriageSessionDetail]):
    pass


class PatientMetricsResponse(ApiResponse):
    definitions: list[MetricDefResponse]
    entries: list[MetricEntryResponse]


class PatientDetailResponse(ApiResponse):
    patient: PatientSummary
    active_plan: PlanSummaryResponse | None = None
    adherence_summary: AdherenceSummaryResponse
    recent_checkins: list[CheckinBriefResponse]
    recent_metrics: list[MetricEntryResponse]
    recent_triage: list[TriageSessionDetail]
    open_escalations: list[EscalationDetail]
    dose_log: list[DoseLogEntryResponse] = Field(default_factory=list)


__all__ = [
    "AdherenceSummaryResponse",
    "CheckinAnswerItemResponse",
    "CheckinBriefResponse",
    "CreatePatientRequest",
    "CreatePatientResponse",
    "DoseLogEntryResponse",
    "InviteResponse",
    "MetricEntryResponse",
    "MetricSource",
    "PatientDetailResponse",
    "PatientListResponse",
    "PatientMetricsResponse",
    "PatientStatus",
    "PatientSummary",
    "QuietHoursSchema",
    "TriageListResponse",
    "TriageSessionDetail",
    "TriageTrigger",
    "UpdatePatientRequest",
]
