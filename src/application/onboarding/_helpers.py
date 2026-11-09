from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time

from domain.errors import ValidationError
from domain.ids import ConsentId, InviteId, PatientId, PatientPseudoId
from domain.schedule import QuietHours

DEFAULT_CONSENT_VERSION: str = "1.0"


@dataclass(frozen=True, slots=True)
class CreatePatientAndInviteResult:
    patient_id: PatientId
    patient_pseudo_id: PatientPseudoId
    invite_id: InviteId
    raw_token: str
    invite_link: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class CreateInviteResult:
    invite_id: InviteId
    patient_id: PatientId
    raw_token: str
    invite_link: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ConsumeInviteResult:
    patient_id: PatientId
    patient_pseudo_id: PatientPseudoId
    display_name: str
    status: str


@dataclass(frozen=True, slots=True)
class RecordConsentsResult:
    patient_id: PatientId
    status: str
    consent_ids: tuple[ConsentId, ...]


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def generate_invite_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(24)
    return (raw, hash_token(raw))


def build_invite_link(bot_username: str, raw_token: str) -> str:
    clean = bot_username.strip().lstrip("@")
    return f"https://t.me/{clean}?start={raw_token}" if clean else ""


def validate_quiet_hours(raw: Mapping[str, str] | None) -> dict[str, object] | None:
    if raw is None:
        return None
    if set(raw.keys()) != {"start", "end"}:
        raise ValidationError("quiet_hours must contain exactly 'start' and 'end'.")
    start_s, end_s = raw["start"], raw["end"]
    if not isinstance(start_s, str) or not isinstance(end_s, str):
        raise ValidationError("quiet_hours values must be HH:MM strings.")
    try:
        sh, sm = (int(p) for p in start_s.split(":"))
        eh, em = (int(p) for p in end_s.split(":"))
        QuietHours(start=time(hour=sh, minute=sm), end=time(hour=eh, minute=em))
    except (ValueError, TypeError) as exc:
        raise ValidationError("Invalid quiet_hours format; expected HH:MM.") from exc
    return {"start": start_s, "end": end_s}
