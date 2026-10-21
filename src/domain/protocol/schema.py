from __future__ import annotations

import math
import re
from datetime import date
from enum import StrEnum
from typing import Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class TriageLevel(StrEnum):
    OK = "ok"
    WATCH = "watch"
    CONTACT_DOCTOR = "contact_doctor"
    URGENT = "urgent"


class PlanItemKind(StrEnum):
    MEDICATION = "medication"
    PROCEDURE = "procedure"
    MEASUREMENT = "measurement"
    ACTIVITY = "activity"


class QuestionType(StrEnum):
    SCALE = "scale"
    BOOL = "bool"
    NUMBER = "number"
    CHOICE = "choice"
    TEXT = "text"


class ConditionSource(StrEnum):
    ANSWER = "answer"
    METRIC = "metric"
    ADHERENCE = "adherence"
    FLAG = "flag"


class ConditionOperator(StrEnum):
    EQ = "=="
    NE = "!="
    LT = "<"
    LE = "<="
    GT = ">"
    GE = ">="
    IN = "in"


TRIAGE_LEVEL_RANK: dict[TriageLevel, int] = {
    TriageLevel.OK: 0,
    TriageLevel.WATCH: 1,
    TriageLevel.CONTACT_DOCTOR: 2,
    TriageLevel.URGENT: 3,
}


def triage_level_rank(level: TriageLevel) -> int:
    return TRIAGE_LEVEL_RANK[level]


def max_triage_level(left: TriageLevel, right: TriageLevel) -> TriageLevel:
    return left if TRIAGE_LEVEL_RANK[left] >= TRIAGE_LEVEL_RANK[right] else right


SYSTEM_URGENT_MESSAGE_KEYS: frozenset[str] = frozenset(
    {
        "urgent_default",
        "urgent_bleeding",
        "urgent_chest_pain",
        "urgent_allergy",
    }
)

MAX_CONDITION_DEPTH: int = 4

_SLUG_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_]{3,64}$")
_SHORT_SLUG_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_]{2,64}$")
_KEY_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_]{1,64}$")
_TIME_HHMM_RE: re.Pattern[str] = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_DATE_ISO_RE: re.Pattern[str] = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_SEMVER_RE: re.Pattern[str] = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def _require_non_blank(v: object, *, max_len: int) -> str:
    if not isinstance(v, str):
        raise ValueError("Expected a string.")
    if not v.strip():
        raise ValueError("String must not be empty or blank.")
    if len(v) > max_len:
        raise ValueError(f"String exceeds maximum length of {max_len}.")
    return v


def _require_pattern(v: object, *, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(v, str):
        raise ValueError(f"Expected a string for {label}.")
    if pattern.fullmatch(v) is None:
        raise ValueError(f"Invalid format for {label}: {v!r}.")
    return v


def _require_strict_bool(v: object) -> bool:
    if not isinstance(v, bool):
        raise ValueError("Expected a boolean value.")
    return v


def _require_strict_int(v: object, *, ge: int, le: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("Expected an integer value (bool is not allowed).")
    if v < ge or v > le:
        raise ValueError(f"Integer value {v} must be between {ge} and {le}.")
    return v


def _require_finite_float(
    v: object,
    *,
    ge: float | None = None,
    le: float | None = None,
) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("Expected a finite number (bool is not allowed).")
    try:
        val = float(v)
    except OverflowError as exc:
        raise ValueError("Number overflows finite float range.") from exc
    if not math.isfinite(val):
        raise ValueError("Number must be finite (NaN/Inf are not allowed).")
    if ge is not None and val < ge:
        raise ValueError(f"Number {val} must be >= {ge}.")
    if le is not None and val > le:
        raise ValueError(f"Number {val} must be <= {le}.")
    return val


def _require_sequence_items(v: object, *, label: str) -> tuple[object, ...]:
    if not isinstance(v, (list, tuple)):
        raise ValueError(f"Expected a list or tuple for {label}.")
    return tuple(v)


def _require_unique(values: tuple[str, ...], *, label: str) -> None:
    seen: set[str] = set()
    for val in values:
        if val in seen:
            raise ValueError(f"Duplicate {label}: {val!r}.")
        seen.add(val)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ScheduleSpec(_StrictModel):
    times: tuple[str, ...] = ()
    interval_hours: int | None = None
    anchor_time: str | None = None
    days_of_week: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7)
    duration_days: int | None = None
    start_on: date | None = None
    end_on: date | None = None

    @field_validator("times", mode="before")
    @classmethod
    def _validate_times(cls, v: object) -> tuple[str, ...]:
        raw = _require_sequence_items(v, label="times")
        parsed = tuple(_require_pattern(item, pattern=_TIME_HHMM_RE, label="time") for item in raw)
        _require_unique(parsed, label="time")
        return parsed

    @field_validator("interval_hours", mode="before")
    @classmethod
    def _validate_interval_hours(cls, v: object) -> int | None:
        if v is None:
            return None
        return _require_strict_int(v, ge=1, le=24)

    @field_validator("anchor_time", mode="before")
    @classmethod
    def _validate_anchor_time(cls, v: object) -> str | None:
        if v is None:
            return None
        return _require_pattern(v, pattern=_TIME_HHMM_RE, label="anchor_time")

    @field_validator("days_of_week", mode="before")
    @classmethod
    def _validate_days_of_week(cls, v: object) -> tuple[int, ...]:
        raw = _require_sequence_items(v, label="days_of_week")
        if not raw:
            raise ValueError("days_of_week must not be empty.")
        parsed = tuple(_require_strict_int(item, ge=1, le=7) for item in raw)
        if len(set(parsed)) != len(parsed):
            raise ValueError("days_of_week must contain unique ISO weekdays.")
        return parsed

    @field_validator("duration_days", mode="before")
    @classmethod
    def _validate_duration_days(cls, v: object) -> int | None:
        if v is None:
            return None
        return _require_strict_int(v, ge=1, le=365)

    @field_validator("start_on", "end_on", mode="before")
    @classmethod
    def _validate_date_not_datetime(cls, v: object) -> date | None:
        if v is None:
            return None
        if type(v) is date:
            return v
        if isinstance(v, str) and _DATE_ISO_RE.fullmatch(v) is not None:
            return date.fromisoformat(v)
        raise ValueError(
            "Expected a calendar date (YYYY-MM-DD string or date object), "
            "not datetime, bytes, or numeric timestamp."
        )

    @model_validator(mode="after")
    def _validate_schedule(self) -> Self:
        has_times = (
            len(self.times) >= 1 and self.interval_hours is None and self.anchor_time is None
        )
        has_interval = (
            len(self.times) == 0
            and self.interval_hours is not None
            and self.anchor_time is not None
        )
        if not (has_times or has_interval):
            raise ValueError(
                "Schedule must specify either non-empty 'times' OR both "
                "'interval_hours' and 'anchor_time' (mutually exclusive)."
            )
        if self.start_on is not None and self.end_on is not None and self.start_on > self.end_on:
            raise ValueError("start_on must be <= end_on.")
        return self


class RemindPolicySpec(_StrictModel):
    repeat_count: int
    repeat_every_min: int
    max_snoozes: int
    snooze_minutes: int

    @field_validator("repeat_count", mode="before")
    @classmethod
    def _validate_repeat_count(cls, v: object) -> int:
        return _require_strict_int(v, ge=0, le=5)

    @field_validator("repeat_every_min", mode="before")
    @classmethod
    def _validate_repeat_every_min(cls, v: object) -> int:
        return _require_strict_int(v, ge=5, le=120)

    @field_validator("max_snoozes", mode="before")
    @classmethod
    def _validate_max_snoozes(cls, v: object) -> int:
        return _require_strict_int(v, ge=0, le=3)

    @field_validator("snooze_minutes", mode="before")
    @classmethod
    def _validate_snooze_minutes(cls, v: object) -> int:
        return _require_strict_int(v, ge=5, le=60)


class EscalationPolicySpec(_StrictModel):
    consecutive_misses: int
    rate_threshold: float
    rate_window_days: int

    @field_validator("consecutive_misses", mode="before")
    @classmethod
    def _validate_consecutive_misses(cls, v: object) -> int:
        return _require_strict_int(v, ge=2, le=10)

    @field_validator("rate_threshold", mode="before")
    @classmethod
    def _validate_rate_threshold(cls, v: object) -> float:
        return _require_finite_float(v, ge=0.1, le=0.95)

    @field_validator("rate_window_days", mode="before")
    @classmethod
    def _validate_rate_window_days(cls, v: object) -> int:
        return _require_strict_int(v, ge=3, le=30)


class PlanItemSpec(_StrictModel):
    key: str | None = None
    kind: PlanItemKind
    title: str
    instructions: str
    schedule: ScheduleSpec
    window_minutes: int
    remind_policy: RemindPolicySpec
    escalation_policy: EscalationPolicySpec

    @field_validator("key", mode="before")
    @classmethod
    def _validate_key(cls, v: object) -> str | None:
        if v is None:
            return None
        return _require_pattern(v, pattern=_KEY_RE, label="plan_item.key")

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, v: object) -> str:
        return _require_non_blank(v, max_len=160)

    @field_validator("instructions", mode="before")
    @classmethod
    def _validate_instructions(cls, v: object) -> str:
        return _require_non_blank(v, max_len=2000)

    @field_validator("window_minutes", mode="before")
    @classmethod
    def _validate_window_minutes(cls, v: object) -> int:
        return _require_strict_int(v, ge=15, le=720)

    @model_validator(mode="after")
    def _validate_window_vs_policy(self) -> Self:
        if self.remind_policy.repeat_every_min >= self.window_minutes:
            raise ValueError("remind_policy.repeat_every_min must be < window_minutes.")
        if self.remind_policy.snooze_minutes >= self.window_minutes:
            raise ValueError("remind_policy.snooze_minutes must be < window_minutes.")
        return self


class QuestionOptionSpec(_StrictModel):
    value: str
    label: str

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, v: object) -> str:
        return _require_non_blank(v, max_len=64)

    @field_validator("label", mode="before")
    @classmethod
    def _validate_label(cls, v: object) -> str:
        return _require_non_blank(v, max_len=160)


class QuestionSpec(_StrictModel):
    id: str
    type: QuestionType
    text: str
    required: bool = True
    min: float | None = None
    max: float | None = None
    options: tuple[QuestionOptionSpec, ...] | None = None

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, v: object) -> str:
        return _require_pattern(v, pattern=_KEY_RE, label="question.id")

    @field_validator("text", mode="before")
    @classmethod
    def _validate_text(cls, v: object) -> str:
        return _require_non_blank(v, max_len=500)

    @field_validator("required", mode="before")
    @classmethod
    def _validate_required(cls, v: object) -> bool:
        return _require_strict_bool(v)

    @field_validator("min", "max", mode="before")
    @classmethod
    def _validate_bounds(cls, v: object) -> float | None:
        if v is None:
            return None
        return _require_finite_float(v)

    @model_validator(mode="after")
    def _validate_question(self) -> Self:
        if self.type in (QuestionType.SCALE, QuestionType.NUMBER):
            if self.min is None or self.max is None:
                raise ValueError(f"Question type '{self.type}' requires both min and max.")
            if self.min >= self.max:
                raise ValueError("Question min must be < max.")
            if self.options is not None:
                raise ValueError(f"Question type '{self.type}' must not define options.")
            if self.type is QuestionType.SCALE and not (
                float(self.min).is_integer() and float(self.max).is_integer()
            ):
                raise ValueError("Scale question min and max must be integer values.")
        elif self.type is QuestionType.CHOICE:
            if self.options is None or len(self.options) < 2:
                raise ValueError("Choice question requires at least 2 options.")
            _require_unique(
                tuple(opt.value for opt in self.options),
                label="question option value",
            )
            if self.min is not None or self.max is not None:
                raise ValueError("Choice question must not define min or max.")
        elif self.type is QuestionType.BOOL and (
            self.min is not None or self.max is not None or self.options is not None
        ):
            raise ValueError("Bool question must not define min, max, or options.")
        elif self.type is QuestionType.TEXT and (
            self.min is not None or self.max is not None or self.options is not None
        ):
            raise ValueError("Text question must not define min, max, or options.")
        return self


class CheckinDefSpec(_StrictModel):
    slug: str
    title: str
    schedule: ScheduleSpec
    questions: tuple[QuestionSpec, ...]

    @field_validator("slug", mode="before")
    @classmethod
    def _validate_slug(cls, v: object) -> str:
        return _require_pattern(v, pattern=_SHORT_SLUG_RE, label="checkin.slug")

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, v: object) -> str:
        return _require_non_blank(v, max_len=160)

    @model_validator(mode="after")
    def _validate_questions(self) -> Self:
        if not self.questions:
            raise ValueError("Checkin must define at least one question.")
        _require_unique(tuple(q.id for q in self.questions), label="question id")
        return self


class MetricDefSpec(_StrictModel):
    key: str
    title: str
    unit: str
    min_value: float
    max_value: float
    schedule: ScheduleSpec | None = None

    @field_validator("key", mode="before")
    @classmethod
    def _validate_key(cls, v: object) -> str:
        return _require_pattern(v, pattern=_KEY_RE, label="metric.key")

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, v: object) -> str:
        return _require_non_blank(v, max_len=120)

    @field_validator("unit", mode="before")
    @classmethod
    def _validate_unit(cls, v: object) -> str:
        return _require_non_blank(v, max_len=32)

    @field_validator("min_value", "max_value", mode="before")
    @classmethod
    def _validate_values(cls, v: object) -> float:
        return _require_finite_float(v)

    @model_validator(mode="after")
    def _validate_bounds(self) -> Self:
        if self.min_value >= self.max_value:
            raise ValueError("Metric min_value must be < max_value.")
        return self


ScalarConditionValue = bool | int | float | str
ConditionValue = ScalarConditionValue | tuple[ScalarConditionValue, ...]


def _validate_scalar_condition_value(v: object) -> ScalarConditionValue:
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        try:
            if not math.isfinite(float(v)):
                raise ValueError("Condition integer value must fit in finite float range.")
        except OverflowError as exc:
            raise ValueError("Condition integer value overflows finite float range.") from exc
        return v
    if isinstance(v, float):
        if not math.isfinite(v):
            raise ValueError("Condition float value must be finite.")
        return v
    if isinstance(v, str):
        return v
    raise ValueError(f"Unsupported condition scalar value type: {type(v).__name__}.")


class ConditionLeaf(_StrictModel):
    source: ConditionSource
    key: str
    op: ConditionOperator
    value: ConditionValue

    @field_validator("key", mode="before")
    @classmethod
    def _validate_key(cls, v: object) -> str:
        return _require_pattern(v, pattern=_KEY_RE, label="condition.key")

    @field_validator("value", mode="before")
    @classmethod
    def _validate_raw_value(cls, v: object) -> ConditionValue:
        if isinstance(v, (list, tuple)):
            return tuple(_validate_scalar_condition_value(item) for item in v)
        return _validate_scalar_condition_value(v)

    @model_validator(mode="after")
    def _validate_op_value_compatibility(self) -> Self:
        if self.op is ConditionOperator.IN:
            if not isinstance(self.value, tuple) or len(self.value) < 1:
                raise ValueError("Operator 'in' requires a non-empty list/tuple of scalars.")
        elif self.op in (
            ConditionOperator.LT,
            ConditionOperator.LE,
            ConditionOperator.GT,
            ConditionOperator.GE,
        ):
            if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
                raise ValueError(
                    f"Operator '{self.op}' requires a finite numeric value (bool is not allowed)."
                )
            try:
                num_val = float(self.value)
            except OverflowError as exc:
                raise ValueError(
                    f"Operator '{self.op}' numeric value overflows finite float range."
                ) from exc
            if not math.isfinite(num_val):
                raise ValueError(
                    f"Operator '{self.op}' requires a finite numeric value (bool is not allowed)."
                )
        else:
            if isinstance(self.value, tuple):
                raise ValueError(f"Operator '{self.op}' requires a scalar value, not a collection.")
        return self


class AllCondition(_StrictModel):
    all: tuple[ConditionNode, ...]

    @model_validator(mode="after")
    def _validate_non_empty(self) -> Self:
        if not self.all:
            raise ValueError("'all' condition requires at least one child node.")
        return self


class AnyCondition(_StrictModel):
    any: tuple[ConditionNode, ...]

    @model_validator(mode="after")
    def _validate_non_empty(self) -> Self:
        if not self.any:
            raise ValueError("'any' condition requires at least one child node.")
        return self


class NotCondition(_StrictModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    not_: ConditionNode = Field(alias="not")


ConditionNode = ConditionLeaf | AllCondition | AnyCondition | NotCondition

AllCondition.model_rebuild()
AnyCondition.model_rebuild()
NotCondition.model_rebuild()


def condition_depth(node: ConditionNode) -> int:
    if isinstance(node, ConditionLeaf):
        return 0
    if isinstance(node, AllCondition):
        return 1 + max(condition_depth(child) for child in node.all)
    if isinstance(node, AnyCondition):
        return 1 + max(condition_depth(child) for child in node.any)
    return 1 + condition_depth(node.not_)


class TriageRuleSpec(_StrictModel):
    code: str
    priority: int
    is_red_flag: bool = False
    level: TriageLevel
    message_key: str
    when: ConditionNode

    @field_validator("code", mode="before")
    @classmethod
    def _validate_code(cls, v: object) -> str:
        return _require_pattern(v, pattern=_KEY_RE, label="triage_rule.code")

    @field_validator("priority", mode="before")
    @classmethod
    def _validate_priority(cls, v: object) -> int:
        return _require_strict_int(v, ge=0, le=10000)

    @field_validator("is_red_flag", mode="before")
    @classmethod
    def _validate_is_red_flag(cls, v: object) -> bool:
        return _require_strict_bool(v)

    @field_validator("message_key", mode="before")
    @classmethod
    def _validate_message_key(cls, v: object) -> str:
        return _require_pattern(v, pattern=_KEY_RE, label="triage_rule.message_key")

    @model_validator(mode="after")
    def _validate_rule_safety(self) -> Self:
        if condition_depth(self.when) > MAX_CONDITION_DEPTH:
            raise ValueError(
                f"Condition nesting depth exceeds MAX_CONDITION_DEPTH ({MAX_CONDITION_DEPTH})."
            )
        if self.is_red_flag and self.level is not TriageLevel.URGENT:
            raise ValueError("Red-flag triage rule must have level='urgent'.")
        if self.level is TriageLevel.URGENT and self.message_key not in SYSTEM_URGENT_MESSAGE_KEYS:
            raise ValueError(
                f"Urgent triage rule message_key {self.message_key!r} must be one of "
                f"SYSTEM_URGENT_MESSAGE_KEYS."
            )
        return self


class FaqItemSpec(_StrictModel):
    key: str
    title: str
    keywords: tuple[str, ...]
    answer: str

    @field_validator("key", mode="before")
    @classmethod
    def _validate_key(cls, v: object) -> str:
        return _require_pattern(v, pattern=_KEY_RE, label="faq.key")

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, v: object) -> str:
        return _require_non_blank(v, max_len=160)

    @field_validator("keywords", mode="before")
    @classmethod
    def _validate_keywords(cls, v: object) -> tuple[str, ...]:
        raw = _require_sequence_items(v, label="faq.keywords")
        if not raw:
            raise ValueError("FAQ item requires at least one keyword.")
        return tuple(_require_non_blank(item, max_len=120) for item in raw)

    @field_validator("answer", mode="before")
    @classmethod
    def _validate_answer(cls, v: object) -> str:
        return _require_non_blank(v, max_len=2000)


class EducationalCardSpec(_StrictModel):
    key: str
    title: str
    body: str
    keywords: tuple[str, ...] = ()

    @field_validator("key", mode="before")
    @classmethod
    def _validate_key(cls, v: object) -> str:
        return _require_pattern(v, pattern=_KEY_RE, label="educational_card.key")

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, v: object) -> str:
        return _require_non_blank(v, max_len=160)

    @field_validator("body", mode="before")
    @classmethod
    def _validate_body(cls, v: object) -> str:
        return _require_non_blank(v, max_len=3000)

    @field_validator("keywords", mode="before")
    @classmethod
    def _validate_keywords(cls, v: object) -> tuple[str, ...]:
        raw = _require_sequence_items(v, label="educational_card.keywords")
        return tuple(_require_non_blank(item, max_len=120) for item in raw)


class ProtocolSpec(_StrictModel):
    slug: str
    version: str
    title: str
    specialty: str
    is_illustrative: bool
    disclaimer: str
    default_timezone: str = "Europe/Moscow"
    plan_items: tuple[PlanItemSpec, ...]
    checkins: tuple[CheckinDefSpec, ...] = ()
    metrics: tuple[MetricDefSpec, ...] = ()
    triage_default_level: TriageLevel = TriageLevel.OK
    triage_rules: tuple[TriageRuleSpec, ...] = ()
    red_flag_keywords: tuple[str, ...] = ()
    faq: tuple[FaqItemSpec, ...] = ()
    educational_cards: tuple[EducationalCardSpec, ...] = ()

    @field_validator("slug", mode="before")
    @classmethod
    def _validate_slug(cls, v: object) -> str:
        return _require_pattern(v, pattern=_SLUG_RE, label="protocol.slug")

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version(cls, v: object) -> str:
        text = _require_non_blank(v, max_len=32)
        return _require_pattern(text, pattern=_SEMVER_RE, label="protocol.version")

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, v: object) -> str:
        return _require_non_blank(v, max_len=160)

    @field_validator("specialty", mode="before")
    @classmethod
    def _validate_specialty(cls, v: object) -> str:
        return _require_non_blank(v, max_len=80)

    @field_validator("is_illustrative", mode="before")
    @classmethod
    def _validate_is_illustrative(cls, v: object) -> bool:
        return _require_strict_bool(v)

    @field_validator("disclaimer", mode="before")
    @classmethod
    def _validate_disclaimer(cls, v: object) -> str:
        return _require_non_blank(v, max_len=500)

    @field_validator("default_timezone", mode="before")
    @classmethod
    def _validate_default_timezone(cls, v: object) -> str:
        tz_name = _require_non_blank(v, max_len=64)
        try:
            ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Invalid IANA timezone: {tz_name!r}.") from exc
        return tz_name

    @field_validator("red_flag_keywords", mode="before")
    @classmethod
    def _validate_red_flag_keywords(cls, v: object) -> tuple[str, ...]:
        raw = _require_sequence_items(v, label="red_flag_keywords")
        return tuple(_require_non_blank(item, max_len=160) for item in raw)

    @model_validator(mode="after")
    def _validate_uniqueness(self) -> Self:
        if not self.plan_items:
            raise ValueError("Protocol must define at least one plan item.")
        _require_unique(
            tuple(item.title.strip().casefold() for item in self.plan_items),
            label="plan_item title",
        )
        _require_unique(
            tuple(item.key for item in self.plan_items if item.key is not None),
            label="plan_item key",
        )
        _require_unique(tuple(c.slug for c in self.checkins), label="checkin slug")
        _require_unique(
            tuple(q.id for c in self.checkins for q in c.questions),
            label="question id across checkins",
        )
        _require_unique(tuple(m.key for m in self.metrics), label="metric key")
        _require_unique(tuple(r.code for r in self.triage_rules), label="triage_rule code")
        _require_unique(tuple(f.key for f in self.faq), label="faq key")
        _require_unique(tuple(e.key for e in self.educational_cards), label="educational_card key")

        known_question_ids = {q.id for c in self.checkins for q in c.questions}
        known_metric_keys = {m.key for m in self.metrics}

        def _check_refs(node: ConditionNode) -> None:
            if isinstance(node, ConditionLeaf):
                if node.source is ConditionSource.ANSWER and node.key not in known_question_ids:
                    raise ValueError(
                        f"Triage rule references unknown answer question id: {node.key!r}."
                    )
                if node.source is ConditionSource.METRIC and node.key not in known_metric_keys:
                    raise ValueError(f"Triage rule references unknown metric key: {node.key!r}.")
                return
            if isinstance(node, AllCondition):
                for child in node.all:
                    _check_refs(child)
                return
            if isinstance(node, AnyCondition):
                for child in node.any:
                    _check_refs(child)
                return
            _check_refs(node.not_)

        for rule in self.triage_rules:
            _check_refs(rule.when)

        return self


__all__ = [
    "MAX_CONDITION_DEPTH",
    "SYSTEM_URGENT_MESSAGE_KEYS",
    "TRIAGE_LEVEL_RANK",
    "AllCondition",
    "AnyCondition",
    "CheckinDefSpec",
    "ConditionLeaf",
    "ConditionNode",
    "ConditionOperator",
    "ConditionSource",
    "ConditionValue",
    "EducationalCardSpec",
    "EscalationPolicySpec",
    "FaqItemSpec",
    "MetricDefSpec",
    "NotCondition",
    "PlanItemKind",
    "PlanItemSpec",
    "ProtocolSpec",
    "QuestionOptionSpec",
    "QuestionSpec",
    "QuestionType",
    "RemindPolicySpec",
    "ScalarConditionValue",
    "ScheduleSpec",
    "TriageLevel",
    "TriageRuleSpec",
    "condition_depth",
    "max_triage_level",
    "triage_level_rank",
]
