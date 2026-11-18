from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ApiResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorDetail(ApiResponse):
    code: str
    message: str
    details: dict[str, object] = Field(default_factory=dict)


class ErrorEnvelope(ApiResponse):
    error: ErrorDetail


class CursorPage[ItemT](ApiResponse):
    items: list[ItemT]
    next_cursor: str | None = None


class HealthLiveResponse(ApiResponse):
    status: Literal["ok"] = "ok"


class HealthReadyResponse(ApiResponse):
    status: Literal["ok", "degraded"]
    db: bool
    redis: bool


class DoctorResponse(ApiResponse):
    id: UUID
    name: str
    email: str
    telegram_bound: bool
    llm_enabled: bool


class LoginRequest(StrictRequest):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class LoginResponse(ApiResponse):
    doctor: DoctorResponse
    csrf_token: str


class MeResponse(ApiResponse):
    id: UUID
    name: str
    email: str
    telegram_bound: bool
    llm_enabled: bool
    global_llm_enabled: bool
    csrf_token: str


class DoctorSettingsUpdateRequest(StrictRequest):
    llm_enabled: bool

    @field_validator("llm_enabled", mode="before")
    @classmethod
    def _validate_strict_bool(cls, v: object) -> bool:
        if not isinstance(v, bool):
            raise ValueError("llm_enabled must be a boolean.")
        return v


class DoctorSettingsResponse(ApiResponse):
    doctor: DoctorResponse


class TelegramBindTokenResponse(ApiResponse):
    bind_url: str
    expires_at: datetime


__all__ = [
    "ApiResponse",
    "CursorPage",
    "DoctorResponse",
    "DoctorSettingsResponse",
    "DoctorSettingsUpdateRequest",
    "ErrorDetail",
    "ErrorEnvelope",
    "HealthLiveResponse",
    "HealthReadyResponse",
    "LoginRequest",
    "LoginResponse",
    "MeResponse",
    "StrictRequest",
    "TelegramBindTokenResponse",
]
