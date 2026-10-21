from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Hashable, Mapping
from functools import lru_cache
from pathlib import Path

import yaml

from domain.errors import DomainError

FormatParam = str | int | float


class I18nError(DomainError):
    """Базовая ошибка загрузки, поиска и форматирования каталога i18n."""

    default_code = "I18N_ERROR"


class I18nCatalogError(I18nError):
    """Ошибка валидации, чтения, плейсхолдеров или инвариантов безопасности каталога i18n."""

    default_code = "I18N_CATALOG_INVALID"


class I18nKeyError(I18nError):
    default_code = "I18N_KEY_NOT_FOUND"


class I18nFormatError(I18nError):
    """Ошибка отсутствующих, лишних или некорректных параметров форматирования i18n."""

    default_code = "I18N_FORMAT_ERROR"


DEFAULT_CATALOG_PATH: Path = Path(__file__).resolve().parent / "ru.yaml"

REQUIRED_URGENT_KEYS: frozenset[str] = frozenset(
    {
        "urgent_default",
        "urgent_bleeding",
        "urgent_chest_pain",
        "urgent_allergy",
    }
)

REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        # Экстренные системные сообщения
        *REQUIRED_URGENT_KEYS,
        # Онбординг, дисклеймеры, риск Telegram и раздельные согласия
        "onboarding_welcome",
        "onboarding_disclaimer",
        "onboarding_telegram_warning",
        "onboarding_consent_prompt",
        "onboarding_consent_reminders",
        "onboarding_consent_doctor",
        "onboarding_consent_required",
        "onboarding_complete",
        "onboarding_invalid_invite",
        "onboarding_declined",
        "doctor_bind_success",
        "doctor_bind_invalid",
        # Кнопки inline и постоянного меню
        "btn_taken",
        "btn_done",
        "btn_skipped",
        "btn_snooze",
        "btn_consent_reminders_off",
        "btn_consent_reminders_on",
        "btn_consent_doctor_off",
        "btn_consent_doctor_on",
        "btn_consent_confirm",
        "btn_consent_decline",
        "btn_ask_doctor",
        "btn_open_consultation",
        "btn_cancel",
        "btn_confirm_pause",
        "btn_confirm_resume",
        "btn_confirm_stop",
        "btn_confirm_delete_step1",
        "btn_confirm_delete_step2",
        "btn_doctor_ack",
        "btn_med_names_show",
        "btn_med_names_hide",
        "btn_take_checkin",
        "btn_quiet_hours",
        "btn_timezone",
        "btn_quiet_22_08",
        "btn_quiet_23_07",
        "btn_quiet_off",
        "btn_quiet_custom",
        "btn_back",
        "btn_skip_forgot",
        "btn_skip_inconvenient",
        "btn_skip_side_effect",
        "btn_skip_out_of_stock",
        # Напоминания, отложение, тихие часы, план и приверженность
        "reminder_neutral",
        "reminder_named",
        "reminder_repeat",
        "reminder_marked_taken",
        "reminder_marked_done",
        "reminder_marked_skipped",
        "skip_reason_prompt",
        "skip_reason_saved",
        "skip_reason_side_effect_followup",
        "reminder_snoozed",
        "reminder_snooze_limit",
        "reminder_already_closed",
        "adherence_soft_nudge",
        "plan_header",
        "plan_empty",
        "plan_updated_notice",
        "plan_completed_notice",
        "progress_empty",
        "progress_header",
        # Опросы самочувствия, оценка визита и неэкстренные исходы триажа
        "checkin_start",
        "checkin_select_prompt",
        "checkin_none",
        "checkin_invalid_answer",
        "checkin_completed",
        "visit_triage_start",
        "ok_default",
        "watch_default",
        "contact_default",
        "contact_missed",
        "contact_insufficient_data",
        # Дневник показателей
        "metrics_select_prompt",
        "metrics_none",
        "metrics_value_prompt",
        "metrics_invalid_value",
        "metrics_saved",
        # Отказы безопасности, FAQ и консультации
        "dose_refusal",
        "faq_select_prompt",
        "faq_empty",
        "faq_fallback_prompt",
        "consultation_prompt",
        "consultation_created",
        "consultation_doctor_reply",
        "consultation_closed",
        "consultation_attachment_saved",
        "consultation_attachment_limit",
        "consultation_attachment_invalid",
        # Команды: /help, /settings, /pause, /resume, /stop, /delete
        "help_text",
        "settings_menu",
        "settings_med_names_updated",
        "settings_quiet_prompt",
        "settings_quiet_custom_prompt",
        "settings_quiet_invalid",
        "settings_quiet_updated",
        "settings_tz_prompt",
        "settings_tz_updated",
        "pause_prompt",
        "pause_activated",
        "resume_activated",
        "stop_prompt",
        "stop_completed",
        "delete_confirm_step1",
        "delete_confirm_step2",
        "delete_completed",
        "action_cancelled",
        # Уведомления врачу и резервные сообщения
        "doctor_alert_urgent",
        "doctor_alert_escalation",
        "doctor_alert_acked",
        "doctor_alert_forbidden",
        "alert_reason_miss_streak",
        "alert_reason_low_rate",
        "alert_reason_red_flag",
        "alert_reason_unreachable",
        "alert_reason_sla",
        "alert_reason_delivery_dead",
        "alert_consultation_triage",
        "alert_consultation_button",
        "alert_consultation_faq_fallback",
        "alert_consultation_dose_question",
        "error_generic",
        "error_not_registered",
        "error_consent_withdrawn",
        "error_unauthorized_callback",
    }
)

_PLACEHOLDER_RE: re.Pattern[str] = re.compile(r"\{([a-z][a-z0-9_]*)\}")
_WHITESPACE_RE: re.Pattern[str] = re.compile(r"\s+")
_EMERGENCY_103_RE: re.Pattern[str] = re.compile(r"\b103\b")
_EMERGENCY_112_RE: re.Pattern[str] = re.compile(r"\b112\b")
_DOSE_UNIT_RE: re.Pattern[str] = re.compile(
    r"(?:(?:\b\d+(?:[.,]\d+)?)|"
    "[\u00bc-\u00be\u2150-\u215e]"
    r")\s*(?:мг|мкг|мл|таблет\w*|таб\.?|капсул\w*|кап(?:л\w*|ел\w*|\.)|доз\w*|грамм\w*|"
    "г"
    r"(?:\b|\.)|единиц\w*|ед(?:\b|\.)|ме(?:\b|\.)|iu(?:\b|\.)|mg|mcg|ml)"
)
_STATIC_SAFETY_KEYS: frozenset[str] = frozenset(
    {
        "dose_refusal",
        "onboarding_disclaimer",
        "onboarding_telegram_warning",
        "help_text",
    }
)
_NUMERIC_CATEGORIES: frozenset[str] = frozenset({"Nd", "Nl", "No"})
_URGENT_FORBIDDEN_PHRASES: tuple[str, ...] = (
    "подождите ответа",
    "ждите ответа",
    "врач уже в курсе",
    "врач скоро ответит",
    "ожидайте врача",
    "ожидайте ответа",
    "увеличьте дозу",
    "уменьшите дозу",
    "примите дополнительно",
    "отмените препарат",
)


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Подкласс YAML SafeLoader, запрещающий слияние (<<) и дубликаты ключей."""

    def construct_mapping(
        self,
        node: yaml.MappingNode,
        deep: bool = False,
    ) -> dict[Hashable, object]:
        mapping: dict[Hashable, object] = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "YAML merge keys are not allowed",
                    key_node.start_mark,
                )
            key: object = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found unhashable key",
                    key_node.start_mark,
                )
            if key in mapping:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _safe_load_unique(raw_text: str) -> object:
    loader = _UniqueKeySafeLoader(raw_text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _normalize_ru(text: str) -> str:
    cleaned = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    normalized = unicodedata.normalize("NFC", cleaned).lower().replace("ё", "е")
    return _WHITESPACE_RE.sub(" ", normalized)


def _has_numeric_char(text: str) -> bool:
    return any(ch.isdigit() or unicodedata.category(ch) in _NUMERIC_CATEGORIES for ch in text)


def _has_emergency_numbers(text: str) -> bool:
    norm = _normalize_ru(text)
    return (
        _EMERGENCY_103_RE.search(text) is not None
        and _EMERGENCY_112_RE.search(text) is not None
        and _EMERGENCY_103_RE.search(norm) is not None
        and _EMERGENCY_112_RE.search(norm) is not None
    )


def _extract_placeholders(key: str, text: str) -> frozenset[str]:
    stripped = _PLACEHOLDER_RE.sub("", text)
    if "{" in stripped or "}" in stripped:
        raise I18nCatalogError(
            f"Malformed placeholder syntax in key '{key}'.",
            details={"key": key},
        )
    return frozenset(_PLACEHOLDER_RE.findall(text))


class I18nCatalog:
    """Неизменяемый каталог русских текстов и проверка инвариантов клинической безопасности."""

    def __init__(self, messages: Mapping[str, str]) -> None:
        validated: dict[str, str] = {}
        for raw_key, raw_value in messages.items():
            key_obj: object = raw_key
            value_obj: object = raw_value
            if not isinstance(key_obj, str) or not key_obj or key_obj != key_obj.strip():
                raise I18nCatalogError(
                    "Invalid i18n key: must be a non-empty trimmed string.",
                    details={"key": repr(key_obj)},
                )
            if not isinstance(value_obj, str) or not value_obj.strip():
                raise I18nCatalogError(
                    f"Invalid i18n value for key '{key_obj}': must be a non-empty string.",
                    details={"key": key_obj},
                )
            validated[key_obj] = value_obj

        missing = REQUIRED_KEYS - set(validated.keys())
        if missing:
            raise I18nCatalogError(
                "Missing required i18n keys.",
                details={"missing": sorted(missing)},
            )

        placeholders: dict[str, frozenset[str]] = {
            k: _extract_placeholders(k, v) for k, v in validated.items()
        }

        for key, value in validated.items():
            if key.startswith("urgent_"):
                if placeholders[key]:
                    raise I18nCatalogError(
                        f"Urgent i18n key '{key}' must not contain placeholders.",
                        details={"key": key, "placeholders": sorted(placeholders[key])},
                    )
                if not _has_emergency_numbers(value):
                    raise I18nCatalogError(
                        f"Urgent i18n key '{key}' must include emergency numbers 103 and 112.",
                        details={"key": key},
                    )
                norm = _normalize_ru(value)
                for phrase in _URGENT_FORBIDDEN_PHRASES:
                    if phrase in norm:
                        raise I18nCatalogError(
                            f"Urgent i18n key '{key}' contains forbidden phrase.",
                            details={"key": key, "phrase": phrase},
                        )
                if _DOSE_UNIT_RE.search(norm) is not None:
                    raise I18nCatalogError(
                        f"Urgent i18n key '{key}' must not contain dosage instructions.",
                        details={"key": key},
                    )

        for static_key in _STATIC_SAFETY_KEYS:
            if placeholders[static_key]:
                raise I18nCatalogError(
                    f"Static safety i18n key '{static_key}' must not contain placeholders.",
                    details={"key": static_key, "placeholders": sorted(placeholders[static_key])},
                )

        for disclaimer_key in ("onboarding_disclaimer", "help_text"):
            disclaimer_val = validated[disclaimer_key]
            if "не является медицинским изделием" not in _normalize_ru(
                disclaimer_val
            ) or not _has_emergency_numbers(disclaimer_val):
                raise I18nCatalogError(
                    f"Key '{disclaimer_key}' must include medical-device disclaimer and 103/112.",
                    details={"key": disclaimer_key},
                )

        if "telegram" not in _normalize_ru(validated["onboarding_telegram_warning"]):
            raise I18nCatalogError(
                "Key 'onboarding_telegram_warning' must reference Telegram.",
                details={"key": "onboarding_telegram_warning"},
            )

        dose_refusal_val = validated["dose_refusal"]
        if "врач" not in _normalize_ru(dose_refusal_val) or _has_numeric_char(dose_refusal_val):
            raise I18nCatalogError(
                "Key 'dose_refusal' must refer to doctor and contain no digits.",
                details={"key": "dose_refusal"},
            )

        self._messages: dict[str, str] = validated
        self._placeholders: dict[str, frozenset[str]] = placeholders

    def get(self, key: str) -> str:
        try:
            return self._messages[key]
        except KeyError as exc:
            raise I18nKeyError(
                f"Unknown i18n key: '{key}'.",
                details={"key": key},
            ) from exc

    def render(self, key: str, /, **params: FormatParam) -> str:
        template = self.get(key)
        for param_name, param_value in params.items():
            raw_value: object = param_value
            if (
                isinstance(raw_value, bool)
                or not isinstance(raw_value, (str, int, float))
                or (isinstance(raw_value, float) and not math.isfinite(raw_value))
            ):
                raise I18nFormatError(
                    f"Invalid parameter type or value for '{param_name}' in key '{key}'.",
                    details={"key": key, "param": param_name, "type": type(raw_value).__name__},
                )

        required = self._placeholders[key]
        provided = frozenset(params.keys())
        if provided != required:
            raise I18nFormatError(
                "Invalid i18n parameters.",
                details={
                    "key": key,
                    "missing": sorted(required - provided),
                    "extra": sorted(provided - required),
                },
            )

        if not required:
            return template

        return _PLACEHOLDER_RE.sub(lambda match: str(params[match.group(1)]), template)

    def has_key(self, key: str) -> bool:
        return key in self._messages

    def keys(self) -> frozenset[str]:
        return frozenset(self._messages.keys())

    def urgent_keys(self) -> frozenset[str]:
        return frozenset(key for key in self._messages if key.startswith("urgent_"))


def load_catalog(path: Path | None = None) -> I18nCatalog:
    catalog_path = path if path is not None else DEFAULT_CATALOG_PATH
    try:
        raw_text = catalog_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise I18nCatalogError(
            f"Failed to read i18n catalog from '{catalog_path}'.",
            details={"path": str(catalog_path)},
        ) from exc

    try:
        parsed: object = _safe_load_unique(raw_text)
    except (yaml.YAMLError, RecursionError) as exc:
        raise I18nCatalogError(
            f"Failed to parse YAML i18n catalog '{catalog_path}'.",
            details={"path": str(catalog_path)},
        ) from exc

    if not isinstance(parsed, dict):
        raise I18nCatalogError(
            "i18n catalog root must be a flat YAML mapping.",
            details={"path": str(catalog_path), "type": type(parsed).__name__},
        )

    validated_mapping: dict[str, str] = {}
    for raw_key, raw_value in parsed.items():
        if not isinstance(raw_key, str) or not isinstance(raw_value, str):
            raise I18nCatalogError(
                "i18n catalog must map string keys to string values.",
                details={"path": str(catalog_path), "key": repr(raw_key)},
            )
        validated_mapping[raw_key] = raw_value

    return I18nCatalog(validated_mapping)


@lru_cache(maxsize=1)
def get_catalog() -> I18nCatalog:
    return load_catalog()


def t(key: str, /, **params: FormatParam) -> str:
    return get_catalog().render(key, **params)


def pluralize_ru(count: int, one: str, few: str, many: str) -> str:
    n = abs(count)
    if 11 <= n % 100 <= 14:
        return many
    mod10 = n % 10
    if mod10 == 1:
        return one
    if 2 <= mod10 <= 4:
        return few
    return many


__all__ = [
    "DEFAULT_CATALOG_PATH",
    "REQUIRED_KEYS",
    "REQUIRED_URGENT_KEYS",
    "FormatParam",
    "I18nCatalog",
    "I18nCatalogError",
    "I18nError",
    "I18nFormatError",
    "I18nKeyError",
    "get_catalog",
    "load_catalog",
    "pluralize_ru",
    "t",
]
