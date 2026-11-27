from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from domain.errors import ValidationError
from domain.ids import EscalationId, OccurrenceId

MAX_CALLBACK_BYTES: int = 64

_HEX32_RE: re.Pattern[str] = re.compile(r"^[0-9a-f]{32}$")
_INDEX_RE: re.Pattern[str] = re.compile(r"^(?:0|[1-9][0-9]?)$")

ReminderAction = Literal["taken", "skipped", "snoozed"]
ConsentAction = Literal["rem", "doc", "ok", "no"]
ConsultationConfirmAction = Literal["open", "cancel"]
ConsentManageAction = Literal["pause", "resume", "stop_ok", "del_step2", "del_ok", "cancel"]
SettingsMenuSection = Literal["qh", "tz", "back"]
QuietHoursPreset = Literal["2208", "2307", "off", "cust"]
SkipReasonCode = Literal["forgot", "inconvenient_time", "side_effect", "out_of_stock"]
SkipFollowupAction = Literal["checkin", "ask"]

_REMINDER_ACTION_TO_CODE: dict[ReminderAction, str] = {
    "taken": "t",
    "skipped": "s",
    "snoozed": "z",
}
_CODE_TO_REMINDER_ACTION: dict[str, ReminderAction] = {
    "t": "taken",
    "s": "skipped",
    "z": "snoozed",
}
_CONSENT_ACTIONS: dict[str, ConsentAction] = {
    "rem": "rem",
    "doc": "doc",
    "ok": "ok",
    "no": "no",
}
_CONSULTATION_ACTIONS: dict[str, ConsultationConfirmAction] = {
    "open": "open",
    "cancel": "cancel",
}
_CONSENT_MANAGE_ACTIONS: dict[str, ConsentManageAction] = {
    "pause": "pause",
    "resume": "resume",
    "stop_ok": "stop_ok",
    "del_step2": "del_step2",
    "del_ok": "del_ok",
    "cancel": "cancel",
}
_SETTINGS_SECTIONS: dict[str, SettingsMenuSection] = {
    "qh": "qh",
    "tz": "tz",
    "back": "back",
}
_QUIET_PRESETS: dict[str, QuietHoursPreset] = {
    "2208": "2208",
    "2307": "2307",
    "off": "off",
    "cust": "cust",
}
_SKIP_REASON_TO_CODE: dict[SkipReasonCode, str] = {
    "forgot": "f",
    "inconvenient_time": "t",
    "side_effect": "s",
    "out_of_stock": "m",
}
_CODE_TO_SKIP_REASON: dict[str, SkipReasonCode] = {
    "f": "forgot",
    "t": "inconvenient_time",
    "s": "side_effect",
    "m": "out_of_stock",
}
_SKIP_FOLLOWUP_TO_CODE: dict[SkipFollowupAction, str] = {
    "checkin": "c",
    "ask": "a",
}
_CODE_TO_SKIP_FOLLOWUP: dict[str, SkipFollowupAction] = {
    "c": "checkin",
    "a": "ask",
}


@dataclass(frozen=True, slots=True)
class ReminderCallback:
    occurrence_id: OccurrenceId
    action: ReminderAction


@dataclass(frozen=True, slots=True)
class ConsentCallback:
    action: ConsentAction


@dataclass(frozen=True, slots=True)
class CheckinAnswerCallback:
    question_idx: int
    option_idx: int


@dataclass(frozen=True, slots=True)
class MetricSelectCallback:
    metric_idx: int


@dataclass(frozen=True, slots=True)
class FaqSelectCallback:
    faq_idx: int


@dataclass(frozen=True, slots=True)
class ConsultationConfirmCallback:
    action: ConsultationConfirmAction


@dataclass(frozen=True, slots=True)
class ConsentManageCallback:
    action: ConsentManageAction


@dataclass(frozen=True, slots=True)
class MedNamesSettingCallback:
    show: bool


@dataclass(frozen=True, slots=True)
class EscalationAckCallback:
    escalation_id: EscalationId


@dataclass(frozen=True, slots=True)
class CheckinSelectCallback:
    checkin_idx: int


@dataclass(frozen=True, slots=True)
class SettingsMenuCallback:
    section: SettingsMenuSection


@dataclass(frozen=True, slots=True)
class QuietHoursPresetCallback:
    preset: QuietHoursPreset


@dataclass(frozen=True, slots=True)
class TimezoneSelectCallback:
    tz_idx: int


@dataclass(frozen=True, slots=True)
class SkipReasonCallback:
    occurrence_id: OccurrenceId
    reason: SkipReasonCode


@dataclass(frozen=True, slots=True)
class SkipFollowupCallback:
    occurrence_id: OccurrenceId
    action: SkipFollowupAction


ParsedCallback = (
    ReminderCallback
    | ConsentCallback
    | CheckinAnswerCallback
    | CheckinSelectCallback
    | MetricSelectCallback
    | FaqSelectCallback
    | ConsultationConfirmCallback
    | ConsentManageCallback
    | MedNamesSettingCallback
    | SettingsMenuCallback
    | QuietHoursPresetCallback
    | TimezoneSelectCallback
    | SkipReasonCallback
    | SkipFollowupCallback
    | EscalationAckCallback
)


def _validate_index(value: int, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 99):
        raise ValidationError(f"Callback {label} must be an integer in 0..99.")
    return value


def _parse_index(raw: str, *, label: str) -> int:
    if _INDEX_RE.fullmatch(raw) is None:
        raise ValidationError(f"Invalid callback {label}: {raw!r}.")
    return int(raw)


def _parse_hex32_uuid(raw: str, *, label: str) -> UUID:
    if _HEX32_RE.fullmatch(raw) is None:
        raise ValidationError(f"Invalid callback {label}: expected 32 lowercase hex chars.")
    return UUID(hex=raw)


def encode_callback(cb: ParsedCallback) -> str:
    """Кодирует callback в компактную строку (<= 64 байт UTF-8)."""
    if isinstance(cb, ReminderCallback):
        code = _REMINDER_ACTION_TO_CODE.get(cb.action)
        if code is None:
            raise ValidationError(f"Unsupported reminder action: {cb.action!r}.")
        encoded = f"r:{cb.occurrence_id.hex}:{code}"
    elif isinstance(cb, ConsentCallback):
        if cb.action not in _CONSENT_ACTIONS:
            raise ValidationError(f"Unsupported consent action: {cb.action!r}.")
        encoded = f"c:{cb.action}"
    elif isinstance(cb, CheckinAnswerCallback):
        q_idx = _validate_index(cb.question_idx, label="question_idx")
        opt_idx = _validate_index(cb.option_idx, label="option_idx")
        encoded = f"q:{q_idx}:{opt_idx}"
    elif isinstance(cb, CheckinSelectCallback):
        c_idx = _validate_index(cb.checkin_idx, label="checkin_idx")
        encoded = f"cs:{c_idx}"
    elif isinstance(cb, MetricSelectCallback):
        m_idx = _validate_index(cb.metric_idx, label="metric_idx")
        encoded = f"m:{m_idx}"
    elif isinstance(cb, FaqSelectCallback):
        f_idx = _validate_index(cb.faq_idx, label="faq_idx")
        encoded = f"f:{f_idx}"
    elif isinstance(cb, ConsultationConfirmCallback):
        if cb.action not in _CONSULTATION_ACTIONS:
            raise ValidationError(f"Unsupported consultation action: {cb.action!r}.")
        encoded = f"k:{cb.action}"
    elif isinstance(cb, ConsentManageCallback):
        if cb.action not in _CONSENT_MANAGE_ACTIONS:
            raise ValidationError(f"Unsupported consent manage action: {cb.action!r}.")
        encoded = f"p:{cb.action}"
    elif isinstance(cb, MedNamesSettingCallback):
        if not isinstance(cb.show, bool):
            raise ValidationError("MedNamesSettingCallback.show must be a boolean.")
        encoded = f"s:med:{'1' if cb.show else '0'}"
    elif isinstance(cb, SettingsMenuCallback):
        if cb.section not in _SETTINGS_SECTIONS:
            raise ValidationError(f"Unsupported settings section: {cb.section!r}.")
        encoded = f"s:{cb.section}"
    elif isinstance(cb, QuietHoursPresetCallback):
        if cb.preset not in _QUIET_PRESETS:
            raise ValidationError(f"Unsupported quiet hours preset: {cb.preset!r}.")
        encoded = f"s:q:{cb.preset}"
    elif isinstance(cb, TimezoneSelectCallback):
        tz_idx = _validate_index(cb.tz_idx, label="tz_idx")
        encoded = f"s:t:{tz_idx}"
    elif isinstance(cb, SkipReasonCallback):
        sr_code = _SKIP_REASON_TO_CODE.get(cb.reason)
        if sr_code is None:
            raise ValidationError(f"Unsupported skip reason: {cb.reason!r}.")
        encoded = f"sr:{cb.occurrence_id.hex}:{sr_code}"
    elif isinstance(cb, SkipFollowupCallback):
        sf_code = _SKIP_FOLLOWUP_TO_CODE.get(cb.action)
        if sf_code is None:
            raise ValidationError(f"Unsupported skip followup action: {cb.action!r}.")
        encoded = f"sf:{cb.occurrence_id.hex}:{sf_code}"
    else:
        encoded = f"e:{cb.escalation_id.hex}:a"

    if len(encoded.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValidationError(f"Encoded callback exceeds {MAX_CALLBACK_BYTES} UTF-8 bytes.")
    return encoded


def parse_callback(raw: str) -> ParsedCallback:
    """Разбирает callback_data по поддерживаемым префиксам, отклоняя неизвестные форматы."""
    if not raw or len(raw.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValidationError("Callback payload is empty or exceeds 64 UTF-8 bytes.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValidationError("Callback payload must not contain whitespace or control characters.")

    parts = raw.split(":")
    prefix = parts[0]

    if prefix == "r" and len(parts) == 3:
        occ_id = OccurrenceId(_parse_hex32_uuid(parts[1], label="occurrence_id"))
        rem_action = _CODE_TO_REMINDER_ACTION.get(parts[2])
        if rem_action is None:
            raise ValidationError("Unknown reminder callback action.")
        return ReminderCallback(occurrence_id=occ_id, action=rem_action)

    if prefix == "c" and len(parts) == 2:
        c_action = _CONSENT_ACTIONS.get(parts[1])
        if c_action is None:
            raise ValidationError("Unknown consent callback action.")
        return ConsentCallback(action=c_action)

    if prefix == "q" and len(parts) == 3:
        return CheckinAnswerCallback(
            question_idx=_parse_index(parts[1], label="question_idx"),
            option_idx=_parse_index(parts[2], label="option_idx"),
        )

    if prefix == "cs" and len(parts) == 2:
        return CheckinSelectCallback(checkin_idx=_parse_index(parts[1], label="checkin_idx"))

    if prefix == "sr" and len(parts) == 3:
        occ_id = OccurrenceId(_parse_hex32_uuid(parts[1], label="occurrence_id"))
        sr_reason = _CODE_TO_SKIP_REASON.get(parts[2])
        if sr_reason is None:
            raise ValidationError("Unknown skip reason callback code.")
        return SkipReasonCallback(occurrence_id=occ_id, reason=sr_reason)

    if prefix == "sf" and len(parts) == 3:
        occ_id = OccurrenceId(_parse_hex32_uuid(parts[1], label="occurrence_id"))
        sf_action = _CODE_TO_SKIP_FOLLOWUP.get(parts[2])
        if sf_action is None:
            raise ValidationError("Unknown skip followup callback code.")
        return SkipFollowupCallback(occurrence_id=occ_id, action=sf_action)

    if prefix == "m" and len(parts) == 2:
        return MetricSelectCallback(metric_idx=_parse_index(parts[1], label="metric_idx"))

    if prefix == "f" and len(parts) == 2:
        return FaqSelectCallback(faq_idx=_parse_index(parts[1], label="faq_idx"))

    if prefix == "k" and len(parts) == 2:
        k_action = _CONSULTATION_ACTIONS.get(parts[1])
        if k_action is None:
            raise ValidationError("Unknown consultation callback action.")
        return ConsultationConfirmCallback(action=k_action)

    if prefix == "p" and len(parts) == 2:
        p_action = _CONSENT_MANAGE_ACTIONS.get(parts[1])
        if p_action is None:
            raise ValidationError("Unknown consent manage callback action.")
        return ConsentManageCallback(action=p_action)

    if prefix == "s" and len(parts) == 2:
        section = _SETTINGS_SECTIONS.get(parts[1])
        if section is None:
            raise ValidationError("Unknown settings menu section.")
        return SettingsMenuCallback(section=section)

    if prefix == "s" and len(parts) == 3 and parts[1] == "med":
        if parts[2] == "1":
            return MedNamesSettingCallback(show=True)
        if parts[2] == "0":
            return MedNamesSettingCallback(show=False)
        raise ValidationError("Invalid med names setting flag.")

    if prefix == "s" and len(parts) == 3 and parts[1] == "q":
        preset = _QUIET_PRESETS.get(parts[2])
        if preset is None:
            raise ValidationError("Unknown quiet hours preset.")
        return QuietHoursPresetCallback(preset=preset)

    if prefix == "s" and len(parts) == 3 and parts[1] == "t":
        return TimezoneSelectCallback(tz_idx=_parse_index(parts[2], label="tz_idx"))

    if prefix == "e" and len(parts) == 3 and parts[2] == "a":
        esc_id = EscalationId(_parse_hex32_uuid(parts[1], label="escalation_id"))
        return EscalationAckCallback(escalation_id=esc_id)

    raise ValidationError("Unsupported or malformed callback payload.")


__all__ = [
    "MAX_CALLBACK_BYTES",
    "CheckinAnswerCallback",
    "CheckinSelectCallback",
    "ConsentAction",
    "ConsentCallback",
    "ConsentManageAction",
    "ConsentManageCallback",
    "ConsultationConfirmAction",
    "ConsultationConfirmCallback",
    "EscalationAckCallback",
    "FaqSelectCallback",
    "MedNamesSettingCallback",
    "MetricSelectCallback",
    "ParsedCallback",
    "QuietHoursPreset",
    "QuietHoursPresetCallback",
    "ReminderAction",
    "ReminderCallback",
    "SettingsMenuCallback",
    "SettingsMenuSection",
    "SkipFollowupAction",
    "SkipFollowupCallback",
    "SkipReasonCallback",
    "SkipReasonCode",
    "TimezoneSelectCallback",
    "encode_callback",
    "parse_callback",
]
