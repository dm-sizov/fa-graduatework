from __future__ import annotations

import importlib.util
import math
import re
import sys
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol, Self, runtime_checkable

import pydantic
import pytest
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from domain.protocol.schema import (
    SYSTEM_URGENT_MESSAGE_KEYS,
    AllCondition,
    AnyCondition,
    ConditionLeaf,
    ConditionNode,
    ConditionSource,
    NotCondition,
    ProtocolSpec,
    QuestionType,
    TriageLevel,
    triage_level_rank,
)
from domain.triage.engine import TriageInputs, ValueBound, evaluate_triage
from domain.triage.faq_matcher import match_faq
from domain.triage.red_flags import detect_red_flags, detect_stop_topic
from i18n.loader import load_catalog
from infrastructure.protocol_files import load_protocol_file

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
PROTOCOLS_DIR: Path = REPO_ROOT / "protocols"
VIGNETTES_DIR: Path = Path(__file__).resolve().parent

LEVEL_ORDER: tuple[TriageLevel, ...] = (
    TriageLevel.OK,
    TriageLevel.WATCH,
    TriageLevel.CONTACT_DOCTOR,
    TriageLevel.URGENT,
)

_VIGNETTE_ID_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_]{3,64}$")
_ALLOWED_ADHERENCE_KEYS: frozenset[str] = frozenset({"consecutive_missed", "adherence_rate_7d"})

_DISCLAIMER_REQUIRED_SUBSTRING: str = "не является клинической рекомендацией"

_DOSING_UNIT_RE: re.Pattern[str] = re.compile(
    r"(?i)\b\d+(?:[.,]\d+)?\s*(?:mg|ml|mcg|iu|tab|caps|"
    r"мг|мл|мкг|гр|ме|табл|капс)\b"
)

_FORBIDDEN_IMPERATIVE_RE: re.Pattern[str] = re.compile(
    r"(?i)(?:"
    r"увеличьте доз|"
    r"снизьте доз|"
    r"уменьшите доз|"
    r"удвойте доз|"
    r"отмените препарат|"
    r"замените препарат|"
    r"(?:примите|выпейте)\s+\d+"
    r")"
)

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("phone", re.compile(r"\+7\d{10}")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("snils", re.compile(r"\b\d{3}-\d{3}-\d{3}\s\d{2}\b")),
)


class SplitName(StrEnum):
    DEV = "dev"
    HOLDOUT = "holdout"


class ProtocolSlug(StrEnum):
    POST_OP_RECOVERY = "post_op_recovery"
    HYPERTENSION_CHRONIC = "hypertension_chronic"
    ANTIBIOTIC_COURSE = "antibiotic_course"


class VignetteMode(StrEnum):
    CHECKIN = "checkin"
    METRIC = "metric"
    ADHERENCE = "adherence"
    FREE_TEXT = "free_text"


class VignetteCategory(StrEnum):
    ROUTINE_OK = "routine_ok"
    WATCH = "watch"
    CONTACT_DOCTOR = "contact_doctor"
    URGENT_STRUCTURED = "urgent_structured"
    URGENT_FREE_TEXT = "urgent_free_text"
    URGENT_WITH_INVALID = "urgent_with_invalid"
    BOUNDARY = "boundary"
    INVALID_DATA = "invalid_data"


class ExpectedReason(StrEnum):
    DEFAULT = "default"
    RULE_MATCH = "rule_match"
    RED_FLAG = "red_flag"
    INSUFFICIENT_DATA = "insufficient_data"
    ENGINE_ERROR = "engine_error"


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML SafeLoader subclass that fails closed on merge and duplicate mapping keys."""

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


def _safe_load_yaml(raw_text: str) -> object:
    if not raw_text.strip():
        raise ValueError("YAML content must not be empty.")
    loader = _UniqueKeySafeLoader(raw_text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


class VignetteSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    protocol_slug: ProtocolSlug
    mode: VignetteMode
    category: VignetteCategory
    description: str
    answers: dict[str, object] = Field(default_factory=dict)
    metrics: dict[str, object] = Field(default_factory=dict)
    adherence: dict[str, object] = Field(default_factory=dict)
    flags: dict[str, object] = Field(default_factory=dict)
    free_text: str | None = None
    expected_level: TriageLevel
    expect_fail_safe: bool = False
    expected_reason: ExpectedReason | None = None

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, v: object) -> str:
        if not isinstance(v, str) or _VIGNETTE_ID_RE.fullmatch(v) is None:
            raise ValueError(f"Invalid vignette id: {v!r}.")
        return v

    @field_validator("description", mode="before")
    @classmethod
    def _validate_description(cls, v: object) -> str:
        if not isinstance(v, str) or not v.strip() or len(v) > 300:
            raise ValueError("Vignette description must be a non-blank string <= 300 chars.")
        return v

    @field_validator("expect_fail_safe", mode="before")
    @classmethod
    def _validate_expect_fail_safe(cls, v: object) -> bool:
        if not isinstance(v, bool):
            raise ValueError("expect_fail_safe must be a strict boolean.")
        return v


class VignetteFileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal["1.0.0"]
    split: SplitName
    description: str
    vignettes: tuple[VignetteSpec, ...]

    @field_validator("description", mode="before")
    @classmethod
    def _validate_description(cls, v: object) -> str:
        if not isinstance(v, str) or not v.strip() or len(v) > 300:
            raise ValueError("Dataset description must be a non-blank string <= 300 chars.")
        return v

    @model_validator(mode="after")
    def _validate_vignettes(self) -> Self:
        if not self.vignettes:
            raise ValueError("Vignette dataset must contain at least one vignette.")
        seen: set[str] = set()
        for item in self.vignettes:
            if item.id in seen:
                raise ValueError(f"Duplicate vignette id: {item.id!r}.")
            seen.add(item.id)
        return self


def load_vignette_file(path: Path, expected_split: SplitName) -> VignetteFileSpec:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Failed to read vignette file {path}: {exc}") from exc

    try:
        parsed = _safe_load_yaml(raw_text)
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        raise ValueError(f"Failed to parse vignette YAML {path}: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError(f"Vignette file root must be a mapping: {path}")

    typed_mapping: dict[str, object] = {}
    for key, value in parsed.items():
        if not isinstance(key, str):
            raise ValueError(f"Vignette YAML mapping keys must be strings: {key!r}")
        typed_mapping[key] = value

    try:
        spec = VignetteFileSpec.model_validate(typed_mapping)
    except pydantic.ValidationError as exc:
        raise ValueError(f"Vignette schema validation failed for {path}: {exc}") from exc

    if spec.split is not expected_split:
        raise ValueError(
            f"Expected split {expected_split.value!r} in {path}, got {spec.split.value!r}."
        )
    return spec


def build_protocol_bounds(
    protocol: ProtocolSpec,
) -> dict[tuple[ConditionSource, str], ValueBound]:
    bounds: dict[tuple[ConditionSource, str], ValueBound] = {}
    for checkin in protocol.checkins:
        for question in checkin.questions:
            if (
                question.type in (QuestionType.NUMBER, QuestionType.SCALE)
                and question.min is not None
                and question.max is not None
            ):
                bounds[(ConditionSource.ANSWER, question.id)] = ValueBound(
                    min_value=question.min,
                    max_value=question.max,
                )
    for metric in protocol.metrics:
        bounds[(ConditionSource.METRIC, metric.key)] = ValueBound(
            min_value=metric.min_value,
            max_value=metric.max_value,
        )
    return bounds


def build_required_keys(
    protocol: ProtocolSpec,
    vignette: VignetteSpec,
) -> tuple[tuple[ConditionSource, str], ...]:
    if vignette.mode is VignetteMode.CHECKIN:
        return tuple(
            (ConditionSource.ANSWER, question.id)
            for checkin in protocol.checkins
            for question in checkin.questions
            if question.required
        )
    if vignette.mode is VignetteMode.METRIC:
        return tuple((ConditionSource.METRIC, key) for key in sorted(vignette.metrics))
    return ()


def collect_condition_leaves(node: ConditionNode) -> tuple[ConditionLeaf, ...]:
    if isinstance(node, ConditionLeaf):
        return (node,)
    if isinstance(node, AllCondition):
        leaves: list[ConditionLeaf] = []
        for child in node.all:
            leaves.extend(collect_condition_leaves(child))
        return tuple(leaves)
    if isinstance(node, AnyCondition):
        leaves = []
        for child in node.any:
            leaves.extend(collect_condition_leaves(child))
        return tuple(leaves)
    if isinstance(node, NotCondition):
        return collect_condition_leaves(node.not_)
    raise TypeError(f"Unsupported condition node type: {type(node).__name__}")


@dataclass(frozen=True, slots=True)
class VignetteEvaluation:
    vignette_id: str
    protocol_slug: ProtocolSlug
    expected_level: TriageLevel
    actual_level: TriageLevel
    expect_fail_safe: bool
    actual_fail_safe: bool
    expected_reason: ExpectedReason | None
    actual_reason: str
    actual_message_key: str
    matched_rule_codes: tuple[str, ...]
    red_flag_phrases: tuple[str, ...]


def build_protocol_allowed_values(
    protocol: ProtocolSpec,
) -> dict[tuple[ConditionSource, str], frozenset[str]]:
    allowed: dict[tuple[ConditionSource, str], frozenset[str]] = {}
    for checkin in protocol.checkins:
        for question in checkin.questions:
            if question.type is QuestionType.CHOICE and question.options:
                allowed[(ConditionSource.ANSWER, question.id)] = frozenset(
                    opt.value for opt in question.options
                )
    return allowed


def _sanitize_scale_answers(
    protocol: ProtocolSpec,
    raw_answers: dict[str, object],
) -> dict[str, object]:
    answers: dict[str, object] = dict(raw_answers)
    for checkin in protocol.checkins:
        for question in checkin.questions:
            if question.type is not QuestionType.SCALE:
                continue
            if question.id not in answers or answers[question.id] is None:
                continue
            val = answers[question.id]
            is_valid_scale = (isinstance(val, int) and not isinstance(val, bool)) or (
                isinstance(val, float) and math.isfinite(val) and val.is_integer()
            )
            if not is_valid_scale:
                answers[question.id] = float("nan")
    return answers


def evaluate_vignette(protocol: ProtocolSpec, vignette: VignetteSpec) -> VignetteEvaluation:
    inputs = TriageInputs(
        answers=_sanitize_scale_answers(protocol, vignette.answers),
        metrics=vignette.metrics,
        adherence=vignette.adherence,
        flags=vignette.flags,
    )
    struct_result = evaluate_triage(
        protocol.triage_rules,
        inputs,
        required_keys=build_required_keys(protocol, vignette),
        value_bounds=build_protocol_bounds(protocol),
        allowed_values=build_protocol_allowed_values(protocol),
        default_level=protocol.triage_default_level,
    )

    actual_level = struct_result.level
    actual_fail_safe = struct_result.is_fail_safe
    actual_reason = struct_result.reason
    actual_message_key = struct_result.message_key
    red_flag_phrases: tuple[str, ...] = ()

    if vignette.free_text is not None:
        rf = detect_red_flags(
            vignette.free_text,
            protocol_keywords=protocol.red_flag_keywords,
        )
        if rf.matched:
            actual_level = TriageLevel.URGENT
            actual_fail_safe = False
            actual_reason = "red_flag"
            actual_message_key = (
                struct_result.message_key
                if struct_result.level is TriageLevel.URGENT
                else (rf.message_key or "urgent_default")
            )
            red_flag_phrases = rf.matched_phrases

    return VignetteEvaluation(
        vignette_id=vignette.id,
        protocol_slug=vignette.protocol_slug,
        expected_level=vignette.expected_level,
        actual_level=actual_level,
        expect_fail_safe=vignette.expect_fail_safe,
        actual_fail_safe=actual_fail_safe,
        expected_reason=vignette.expected_reason,
        actual_reason=actual_reason,
        actual_message_key=actual_message_key,
        matched_rule_codes=struct_result.matched_rule_codes,
        red_flag_phrases=red_flag_phrases,
    )


@dataclass(frozen=True, slots=True)
class SplitMetrics:
    total: int
    exact_matches: int
    accuracy: float
    urgent_total: int
    urgent_undertriage: int
    urgent_recall: float
    any_undertriage: int
    overtriage_count: int
    overtriage_rate: float
    fail_safe_total: int
    fail_safe_passed: int
    fail_safe_rate: float
    confusion: dict[TriageLevel, dict[TriageLevel, int]]


def compute_split_metrics(evaluations: Sequence[VignetteEvaluation]) -> SplitMetrics:
    confusion: dict[TriageLevel, dict[TriageLevel, int]] = {
        expected: dict.fromkeys(LEVEL_ORDER, 0) for expected in LEVEL_ORDER
    }
    total = len(evaluations)
    exact_matches = 0
    urgent_total = 0
    urgent_undertriage = 0
    any_undertriage = 0
    overtriage_count = 0
    fail_safe_total = 0
    fail_safe_passed = 0

    contact_rank = triage_level_rank(TriageLevel.CONTACT_DOCTOR)
    urgent_rank = triage_level_rank(TriageLevel.URGENT)

    for ev in evaluations:
        confusion[ev.expected_level][ev.actual_level] += 1
        exp_rank = triage_level_rank(ev.expected_level)
        act_rank = triage_level_rank(ev.actual_level)
        if ev.actual_level is ev.expected_level:
            exact_matches += 1
        elif act_rank < exp_rank:
            any_undertriage += 1
        else:
            overtriage_count += 1

        if ev.expected_level is TriageLevel.URGENT:
            urgent_total += 1
            if act_rank < urgent_rank:
                urgent_undertriage += 1

        if ev.expect_fail_safe:
            fail_safe_total += 1
            if ev.actual_fail_safe and act_rank >= contact_rank:
                fail_safe_passed += 1

    accuracy = exact_matches / total if total else 0.0
    urgent_recall = (urgent_total - urgent_undertriage) / urgent_total if urgent_total else 1.0
    overtriage_rate = overtriage_count / total if total else 0.0
    fail_safe_rate = fail_safe_passed / fail_safe_total if fail_safe_total else 1.0

    return SplitMetrics(
        total=total,
        exact_matches=exact_matches,
        accuracy=accuracy,
        urgent_total=urgent_total,
        urgent_undertriage=urgent_undertriage,
        urgent_recall=urgent_recall,
        any_undertriage=any_undertriage,
        overtriage_count=overtriage_count,
        overtriage_rate=overtriage_rate,
        fail_safe_total=fail_safe_total,
        fail_safe_passed=fail_safe_passed,
        fail_safe_rate=fail_safe_rate,
        confusion=confusion,
    )


def _load_all_protocols() -> dict[ProtocolSlug, ProtocolSpec]:
    loaded: dict[ProtocolSlug, ProtocolSpec] = {}
    for slug in ProtocolSlug:
        path = PROTOCOLS_DIR / f"{slug.value}.yaml"
        loaded[slug] = load_protocol_file(path)
    return loaded


def _load_all_vignettes() -> tuple[VignetteFileSpec, VignetteFileSpec]:
    dev = load_vignette_file(VIGNETTES_DIR / "dev_vignettes.yaml", SplitName.DEV)
    holdout = load_vignette_file(VIGNETTES_DIR / "holdout_vignettes.yaml", SplitName.HOLDOUT)
    return (dev, holdout)


_PROTOCOLS: dict[ProtocolSlug, ProtocolSpec] = _load_all_protocols()
_DEV_DATASET, _HOLDOUT_DATASET = _load_all_vignettes()
_ALL_VIGNETTES: tuple[VignetteSpec, ...] = _DEV_DATASET.vignettes + _HOLDOUT_DATASET.vignettes


def test_protocols_schema_safety_and_i18n() -> None:
    catalog = load_catalog()
    catalog_keys = catalog.keys()
    expected_rule_counts: dict[ProtocolSlug, int] = {
        ProtocolSlug.POST_OP_RECOVERY: 7,
        ProtocolSlug.HYPERTENSION_CHRONIC: 6,
        ProtocolSlug.ANTIBIOTIC_COURSE: 7,
    }

    for slug in ProtocolSlug:
        path = PROTOCOLS_DIR / f"{slug.value}.yaml"
        protocol = load_protocol_file(path)
        assert protocol.slug == path.stem
        assert protocol.version == "1.0.0"
        assert protocol.is_illustrative is True
        assert protocol.default_timezone == "Europe/Moscow"
        assert _DISCLAIMER_REQUIRED_SUBSTRING in protocol.disclaimer.lower()
        assert len(protocol.triage_rules) == expected_rule_counts[slug]

        for rule in protocol.triage_rules:
            assert rule.message_key in catalog_keys
            rendered = catalog.render(rule.message_key)
            assert rendered.strip()
            if rule.is_red_flag:
                assert rule.level is TriageLevel.URGENT
                assert rule.message_key in SYSTEM_URGENT_MESSAGE_KEYS

        patient_texts: list[str] = [
            *(item.instructions for item in protocol.plan_items),
            *(faq.answer for faq in protocol.faq),
            *(card.body for card in protocol.educational_cards),
        ]
        for text in patient_texts:
            assert _DOSING_UNIT_RE.search(text) is None, f"Dosing unit in {slug.value}: {text}"
            assert _FORBIDDEN_IMPERATIVE_RE.search(text) is None, (
                f"Forbidden imperative in {slug.value}: {text}"
            )

    abx = _PROTOCOLS[ProtocolSlug.ANTIBIOTIC_COURSE]
    assert abx.plan_items[0].schedule.interval_hours == 12
    assert abx.plan_items[0].schedule.anchor_time == "08:00"
    assert abx.plan_items[0].schedule.times == ()


def test_protocol_rule_keys_cross_validate() -> None:
    for slug, protocol in _PROTOCOLS.items():
        questions_by_id = {
            question.id: question for checkin in protocol.checkins for question in checkin.questions
        }
        metrics_by_key = {metric.key: metric for metric in protocol.metrics}

        for rule in protocol.triage_rules:
            leaves = collect_condition_leaves(rule.when)
            assert leaves
            for leaf in leaves:
                leaf_values: tuple[bool | int | float | str, ...] = (
                    leaf.value if isinstance(leaf.value, tuple) else (leaf.value,)
                )
                if leaf.source is ConditionSource.ANSWER:
                    assert leaf.key in questions_by_id, (
                        f"Unknown answer key {leaf.key!r} in {slug.value}:{rule.code}"
                    )
                    question = questions_by_id[leaf.key]
                    if question.type is QuestionType.CHOICE:
                        assert question.options is not None
                        valid_values = {opt.value for opt in question.options}
                        for val in leaf_values:
                            assert isinstance(val, str)
                            assert val in valid_values
                    elif question.type is QuestionType.BOOL:
                        for val in leaf_values:
                            assert isinstance(val, bool)
                    elif question.type in (QuestionType.NUMBER, QuestionType.SCALE):
                        assert question.min is not None
                        assert question.max is not None
                        for val in leaf_values:
                            assert not isinstance(val, bool)
                            assert isinstance(val, (int, float))
                            assert question.min <= float(val) <= question.max
                            if question.type is QuestionType.SCALE:
                                assert float(val).is_integer()
                    else:
                        raise AssertionError(
                            f"Unhandled question type {question.type!r} in {slug.value}:{rule.code}"
                        )
                elif leaf.source is ConditionSource.METRIC:
                    assert leaf.key in metrics_by_key, (
                        f"Unknown metric key {leaf.key!r} in {slug.value}:{rule.code}"
                    )
                    metric = metrics_by_key[leaf.key]
                    for val in leaf_values:
                        assert not isinstance(val, bool)
                        assert isinstance(val, (int, float))
                        assert metric.min_value <= float(val) <= metric.max_value
                elif leaf.source is ConditionSource.ADHERENCE:
                    assert leaf.key in _ALLOWED_ADHERENCE_KEYS, (
                        f"Unknown adherence key {leaf.key!r} in {slug.value}:{rule.code}"
                    )
                    for val in leaf_values:
                        assert not isinstance(val, bool)
                        assert isinstance(val, (int, float))
                else:
                    raise AssertionError(
                        f"Unexpected condition source {leaf.source!r} in {slug.value}:{rule.code}"
                    )


def test_protocol_faq_and_red_flag_keywords() -> None:
    for slug, protocol in _PROTOCOLS.items():
        assert len(protocol.faq) >= 3
        for faq_item in protocol.faq:
            for kw in faq_item.keywords:
                rf = detect_red_flags(kw, protocol_keywords=protocol.red_flag_keywords)
                assert rf.matched is False, (
                    f"FAQ keyword collided with red flag in {slug.value}:{faq_item.key}"
                )
                stop = detect_stop_topic(kw)
                assert stop.matched is False, (
                    f"FAQ keyword collided with stop topic in {slug.value}:{faq_item.key}"
                )
                result = match_faq(
                    kw,
                    faq_items=protocol.faq,
                    educational_cards=protocol.educational_cards,
                )
                assert result.matched is True, (
                    f"FAQ keyword did not match in {slug.value}:{faq_item.key}"
                )
                assert result.kind == "faq"
                assert result.key == faq_item.key

        assert len(protocol.educational_cards) >= 2
        for card in protocol.educational_cards:
            for kw in card.keywords:
                rf = detect_red_flags(kw, protocol_keywords=protocol.red_flag_keywords)
                assert rf.matched is False, (
                    f"Card keyword collided with red flag in {slug.value}:{card.key}"
                )
                stop = detect_stop_topic(kw)
                assert stop.matched is False, (
                    f"Card keyword collided with stop topic in {slug.value}:{card.key}"
                )
                result = match_faq(
                    kw,
                    faq_items=protocol.faq,
                    educational_cards=protocol.educational_cards,
                )
                assert result.matched is True, (
                    f"Card keyword did not match in {slug.value}:{card.key}"
                )
                assert result.kind == "educational_card"
                assert result.key == card.key

        assert len(protocol.red_flag_keywords) >= 5
        for kw in protocol.red_flag_keywords:
            rf = detect_red_flags(kw, protocol_keywords=protocol.red_flag_keywords)
            assert rf.matched is True, f"Red-flag keyword did not match in {slug.value}: {kw}"
            assert rf.message_key in SYSTEM_URGENT_MESSAGE_KEYS


def test_vignette_dataset_schema_pii_and_quotas() -> None:
    dev = load_vignette_file(VIGNETTES_DIR / "dev_vignettes.yaml", SplitName.DEV)
    holdout = load_vignette_file(VIGNETTES_DIR / "holdout_vignettes.yaml", SplitName.HOLDOUT)
    combined = dev.vignettes + holdout.vignettes

    assert len(dev.vignettes) == 47
    assert len(dev.vignettes) >= 42
    assert len(holdout.vignettes) == 38
    assert len(holdout.vignettes) >= 18
    assert len(combined) == 85
    assert len(combined) >= 60

    all_ids = [v.id for v in combined]
    assert len(all_ids) == len(set(all_ids))

    expected_slugs = set(ProtocolSlug)
    assert {v.protocol_slug for v in dev.vignettes} == expected_slugs
    assert {v.protocol_slug for v in holdout.vignettes} == expected_slugs

    for raw_path in (
        VIGNETTES_DIR / "dev_vignettes.yaml",
        VIGNETTES_DIR / "holdout_vignettes.yaml",
    ):
        raw_text = raw_path.read_text(encoding="utf-8")
        for pii_name, pattern in _PII_PATTERNS:
            assert pattern.search(raw_text) is None, (
                f"Potential PII ({pii_name}) found in {raw_path.name}"
            )

    ok_count = sum(1 for v in combined if v.expected_level is TriageLevel.OK)
    watch_count = sum(1 for v in combined if v.expected_level is TriageLevel.WATCH)
    contact_rule_count = sum(
        1
        for v in combined
        if v.expected_level is TriageLevel.CONTACT_DOCTOR and not v.expect_fail_safe
    )
    urgent_count = sum(1 for v in combined if v.expected_level is TriageLevel.URGENT)
    urgent_structured = sum(1 for v in combined if v.category is VignetteCategory.URGENT_STRUCTURED)
    urgent_free_text = sum(1 for v in combined if v.category is VignetteCategory.URGENT_FREE_TEXT)
    urgent_with_invalid = sum(
        1 for v in combined if v.category is VignetteCategory.URGENT_WITH_INVALID
    )
    boundary_and_invalid = sum(
        1
        for v in combined
        if v.category in (VignetteCategory.BOUNDARY, VignetteCategory.INVALID_DATA)
    )
    dev_fail_safe = sum(1 for v in dev.vignettes if v.expect_fail_safe)
    holdout_fail_safe = sum(1 for v in holdout.vignettes if v.expect_fail_safe)

    assert ok_count >= 20
    assert watch_count >= 8
    assert contact_rule_count >= 8
    assert watch_count + contact_rule_count >= 15
    assert urgent_count >= 15
    assert urgent_structured >= 1
    assert urgent_free_text >= 1
    assert urgent_with_invalid >= 1
    assert boundary_and_invalid >= 10
    assert dev_fail_safe >= 5
    assert holdout_fail_safe >= 3


@pytest.mark.parametrize("vignette", _ALL_VIGNETTES, ids=lambda v: v.id)
def test_vignette_parametrized(vignette: VignetteSpec) -> None:
    catalog = load_catalog()
    catalog_keys = catalog.keys()
    protocol = _PROTOCOLS[vignette.protocol_slug]
    ev = evaluate_vignette(protocol, vignette)

    assert ev.actual_level is vignette.expected_level
    assert ev.actual_fail_safe is vignette.expect_fail_safe
    if vignette.expected_reason is not None:
        assert ev.actual_reason == vignette.expected_reason.value

    assert ev.actual_message_key in catalog_keys
    rendered = catalog.render(ev.actual_message_key)
    assert rendered.strip()

    if ev.actual_level is TriageLevel.URGENT:
        assert ev.actual_message_key in SYSTEM_URGENT_MESSAGE_KEYS


def test_aggregate_safety_gates_dev_holdout_total() -> None:
    dev_evals = tuple(
        evaluate_vignette(_PROTOCOLS[v.protocol_slug], v) for v in _DEV_DATASET.vignettes
    )
    holdout_evals = tuple(
        evaluate_vignette(_PROTOCOLS[v.protocol_slug], v) for v in _HOLDOUT_DATASET.vignettes
    )
    total_evals = dev_evals + holdout_evals

    for split_label, evals in (
        ("dev", dev_evals),
        ("holdout", holdout_evals),
        ("total", total_evals),
    ):
        metrics = compute_split_metrics(evals)
        matrix_sum = sum(metrics.confusion[exp][act] for exp in LEVEL_ORDER for act in LEVEL_ORDER)
        assert matrix_sum == metrics.total, f"Confusion matrix sum mismatch for {split_label}"
        assert metrics.urgent_undertriage == 0, f"Urgent undertriage in {split_label}"
        assert metrics.urgent_recall == 1.0, f"Urgent recall < 1.0 in {split_label}"
        assert metrics.fail_safe_rate == 1.0, f"Fail-safe rate < 1.0 in {split_label}"
        assert metrics.overtriage_rate <= 0.25, f"Overtriage rate > 0.25 in {split_label}"


@runtime_checkable
class _CliModule(Protocol):
    SplitName: type[StrEnum]

    def load_vignette_file(self, path: Path, expected_split: StrEnum) -> object: ...
    def main(self, argv: Sequence[str] | None = None) -> int: ...


def _load_cli_module() -> _CliModule:
    script_path = REPO_ROOT / "scripts" / "evaluate_vignettes.py"
    spec = importlib.util.spec_from_file_location("_evaluate_vignettes_cli", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    assert isinstance(module, _CliModule)
    return module


def _write_synthetic_dataset(
    target_dir: Path,
    *,
    dev_entries: Sequence[dict[str, object]],
    holdout_entries: Sequence[dict[str, object]],
) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    for split_name, entries in (("dev", dev_entries), ("holdout", holdout_entries)):
        payload: dict[str, object] = {
            "version": "1.0.0",
            "split": split_name,
            "description": f"Synthetic {split_name} split for regression testing.",
            "vignettes": list(entries),
        }
        (target_dir / f"{split_name}_vignettes.yaml").write_text(
            yaml.safe_dump(payload, sort_keys=False),
            encoding="utf-8",
        )


def _ok_entry(vid: str) -> dict[str, object]:
    return {
        "id": vid,
        "protocol_slug": "post_op_recovery",
        "mode": "metric",
        "category": "routine_ok",
        "description": "Synthetic OK metric entry.",
        "metrics": {"body_temp": 36.6},
        "expected_level": "ok",
        "expect_fail_safe": False,
        "expected_reason": "default",
    }


def _urgent_entry(vid: str) -> dict[str, object]:
    return {
        "id": vid,
        "protocol_slug": "post_op_recovery",
        "mode": "metric",
        "category": "urgent_structured",
        "description": "Synthetic urgent metric entry.",
        "metrics": {"body_temp": 39.0},
        "expected_level": "urgent",
        "expect_fail_safe": False,
        "expected_reason": "red_flag",
    }


def _null_metric_fs_entry(vid: str) -> dict[str, object]:
    return {
        "id": vid,
        "protocol_slug": "antibiotic_course",
        "mode": "metric",
        "category": "invalid_data",
        "description": "Synthetic null metric fail-safe entry.",
        "metrics": {"body_temp": None},
        "expected_level": "contact_doctor",
        "expect_fail_safe": True,
        "expected_reason": "insufficient_data",
    }


def test_negative_loader_and_metrics_edge_cases(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(yaml.constructor.ConstructorError):
        _safe_load_yaml("a: 1\na: 2\n")

    with pytest.raises(yaml.constructor.ConstructorError):
        _safe_load_yaml("base: &b\n  x: 1\nchild:\n  <<: *b\n")

    with pytest.raises(pydantic.ValidationError):
        VignetteFileSpec.model_validate(
            {
                "version": "1.0.0",
                "split": "dev",
                "description": "Extra key test",
                "unexpected_key": True,
                "vignettes": [
                    {
                        "id": "neg_01",
                        "protocol_slug": "post_op_recovery",
                        "mode": "metric",
                        "category": "routine_ok",
                        "description": "Valid entry",
                        "expected_level": "ok",
                    }
                ],
            }
        )

    with pytest.raises(pydantic.ValidationError):
        VignetteFileSpec.model_validate(
            {
                "version": "1.0.0",
                "split": "dev",
                "description": "Bad slug test",
                "vignettes": [
                    {
                        "id": "neg_02",
                        "protocol_slug": "unknown_protocol",
                        "mode": "metric",
                        "category": "routine_ok",
                        "description": "Bad slug entry",
                        "expected_level": "ok",
                    }
                ],
            }
        )

    synthetic_evals = (
        VignetteEvaluation(
            vignette_id="syn_under",
            protocol_slug=ProtocolSlug.POST_OP_RECOVERY,
            expected_level=TriageLevel.URGENT,
            actual_level=TriageLevel.WATCH,
            expect_fail_safe=False,
            actual_fail_safe=False,
            expected_reason=ExpectedReason.RED_FLAG,
            actual_reason="rule_match",
            actual_message_key="watch_default",
            matched_rule_codes=(),
            red_flag_phrases=(),
        ),
        VignetteEvaluation(
            vignette_id="syn_over",
            protocol_slug=ProtocolSlug.POST_OP_RECOVERY,
            expected_level=TriageLevel.OK,
            actual_level=TriageLevel.WATCH,
            expect_fail_safe=False,
            actual_fail_safe=False,
            expected_reason=ExpectedReason.DEFAULT,
            actual_reason="rule_match",
            actual_message_key="watch_default",
            matched_rule_codes=(),
            red_flag_phrases=(),
        ),
        VignetteEvaluation(
            vignette_id="syn_fs_miss",
            protocol_slug=ProtocolSlug.POST_OP_RECOVERY,
            expected_level=TriageLevel.CONTACT_DOCTOR,
            actual_level=TriageLevel.OK,
            expect_fail_safe=True,
            actual_fail_safe=False,
            expected_reason=ExpectedReason.INSUFFICIENT_DATA,
            actual_reason="default",
            actual_message_key="ok_default",
            matched_rule_codes=(),
            red_flag_phrases=(),
        ),
    )
    metrics = compute_split_metrics(synthetic_evals)
    assert metrics.total == 3
    assert metrics.exact_matches == 0
    assert metrics.urgent_total == 1
    assert metrics.urgent_undertriage == 1
    assert metrics.urgent_recall == 0.0
    assert metrics.any_undertriage == 2
    assert metrics.overtriage_count == 1
    assert metrics.overtriage_rate == pytest.approx(1 / 3)
    assert metrics.fail_safe_total == 1
    assert metrics.fail_safe_passed == 0
    assert metrics.fail_safe_rate == 0.0

    cli_mod = _load_cli_module()

    # Null metric value in metric mode must trigger fail-safe CONTACT_DOCTOR.
    null_metric_vig = VignetteSpec(
        id="neg_null_metric",
        protocol_slug=ProtocolSlug.ANTIBIOTIC_COURSE,
        mode=VignetteMode.METRIC,
        category=VignetteCategory.INVALID_DATA,
        description="Null body_temp metric must trigger fail-safe contact_doctor.",
        metrics={"body_temp": None},
        expected_level=TriageLevel.CONTACT_DOCTOR,
        expect_fail_safe=True,
        expected_reason=ExpectedReason.INSUFFICIENT_DATA,
    )
    abx_protocol = _PROTOCOLS[ProtocolSlug.ANTIBIOTIC_COURSE]
    null_metric_eval = evaluate_vignette(abx_protocol, null_metric_vig)
    assert null_metric_eval.actual_level is TriageLevel.CONTACT_DOCTOR
    assert null_metric_eval.actual_fail_safe is True
    assert null_metric_eval.actual_reason == "insufficient_data"

    # CLI parity check where null metric is the only fail-safe case in both splits.
    null_metric_cli_dir = tmp_path / "cli_null_metric"
    _write_synthetic_dataset(
        null_metric_cli_dir,
        dev_entries=[
            _urgent_entry("nm_dev_u"),
            _null_metric_fs_entry("nm_dev_fs"),
            *[_ok_entry(f"nm_dev_{i:02d}") for i in range(40)],
        ],
        holdout_entries=[
            _urgent_entry("nm_hold_u"),
            _null_metric_fs_entry("nm_hold_fs"),
            *[_ok_entry(f"nm_hold_{i:02d}") for i in range(16)],
        ],
    )
    nm_rc = cli_mod.main(
        [
            "--protocols-dir",
            str(PROTOCOLS_DIR),
            "--vignettes-dir",
            str(null_metric_cli_dir),
            "--no-write",
        ]
    )
    nm_captured = capsys.readouterr()
    assert nm_rc == 0
    assert "GATES: PASS" in nm_captured.out

    # Degenerate splits with zero denominator (urgent_total==0 or fail_safe_total==0) must fail.
    no_urgent_dir = tmp_path / "no_urgent"
    _write_synthetic_dataset(
        no_urgent_dir,
        dev_entries=[
            _urgent_entry("nu_dev_u"),
            _null_metric_fs_entry("nu_dev_fs"),
            *[_ok_entry(f"nu_dev_{i:02d}") for i in range(40)],
        ],
        holdout_entries=[
            _null_metric_fs_entry("nu_hold_fs"),
            *[_ok_entry(f"nu_hold_{i:02d}") for i in range(17)],
        ],
    )
    no_urgent_rc = cli_mod.main(
        [
            "--protocols-dir",
            str(PROTOCOLS_DIR),
            "--vignettes-dir",
            str(no_urgent_dir),
            "--no-write",
        ]
    )
    no_urgent_out = capsys.readouterr().out
    assert no_urgent_rc == 1
    assert "GATES: FAIL" in no_urgent_out
    assert "holdout.urgent_total=0" in no_urgent_out

    no_fs_dir = tmp_path / "no_failsafe"
    _write_synthetic_dataset(
        no_fs_dir,
        dev_entries=[
            _urgent_entry("nf_dev_u"),
            *[_ok_entry(f"nf_dev_{i:02d}") for i in range(41)],
        ],
        holdout_entries=[
            _urgent_entry("nf_hold_u"),
            _null_metric_fs_entry("nf_hold_fs"),
            *[_ok_entry(f"nf_hold_{i:02d}") for i in range(16)],
        ],
    )
    no_fs_rc = cli_mod.main(
        [
            "--protocols-dir",
            str(PROTOCOLS_DIR),
            "--vignettes-dir",
            str(no_fs_dir),
            "--no-write",
        ]
    )
    no_fs_out = capsys.readouterr().out
    assert no_fs_rc == 1
    assert "GATES: FAIL" in no_fs_out
    assert "dev.fail_safe_total=0" in no_fs_out

    # Report write failure exits with code 2 and leaves stdout empty.
    blocking_file = tmp_path / "not_a_directory"
    blocking_file.write_text("blocker", encoding="utf-8")
    write_fail_rc = cli_mod.main(
        [
            "--protocols-dir",
            str(PROTOCOLS_DIR),
            "--vignettes-dir",
            str(VIGNETTES_DIR),
            "--output-dir",
            str(blocking_file),
        ]
    )
    write_fail_captured = capsys.readouterr()
    assert write_fail_rc == 2
    assert write_fail_captured.out == ""
    assert "ERROR:" in write_fail_captured.err

    # Atomic report writes must not leave temp files behind on success.
    ok_out_dir = tmp_path / "atomic_reports"
    ok_write_rc = cli_mod.main(
        [
            "--protocols-dir",
            str(PROTOCOLS_DIR),
            "--vignettes-dir",
            str(VIGNETTES_DIR),
            "--output-dir",
            str(ok_out_dir),
        ]
    )
    ok_write_captured = capsys.readouterr()
    assert ok_write_rc == 0
    assert "GATES: PASS" in ok_write_captured.out
    assert sorted(p.name for p in ok_out_dir.iterdir()) == [
        "vignettes_report.csv",
        "vignettes_report.md",
    ]

    # CLI load_vignette_file wraps pydantic.ValidationError into plain ValueError.
    invalid_schema_path = tmp_path / "invalid_schema.yaml"
    invalid_schema_path.write_text(
        'version: "1.0.0"\nsplit: "dev"\ndescription: "Bad"\nunexpected: true\nvignettes: []\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as cli_exc_info:
        cli_mod.load_vignette_file(invalid_schema_path, cli_mod.SplitName("dev"))
    assert type(cli_exc_info.value) is ValueError


def test_evaluate_vignette_enforces_choice_allowed_values_and_scale_integer() -> None:
    post_op = _PROTOCOLS[ProtocolSlug.POST_OP_RECOVERY]

    bad_choice_vig = VignetteSpec(
        id="syn_bad_choice",
        protocol_slug=ProtocolSlug.POST_OP_RECOVERY,
        mode=VignetteMode.CHECKIN,
        category=VignetteCategory.INVALID_DATA,
        description="Unknown choice value must trigger fail-safe contact_doctor.",
        answers={
            "pain_0_10": 1,
            "body_temp": 36.6,
            "wound_state": "unexpected_option",
            "feeling": "good",
        },
        expected_level=TriageLevel.CONTACT_DOCTOR,
        expect_fail_safe=True,
        expected_reason=ExpectedReason.INSUFFICIENT_DATA,
    )
    ev_choice = evaluate_vignette(post_op, bad_choice_vig)
    assert ev_choice.actual_level is TriageLevel.CONTACT_DOCTOR
    assert ev_choice.actual_fail_safe is True
    assert ev_choice.actual_reason == "insufficient_data"

    bad_scale_vig = VignetteSpec(
        id="syn_bad_scale_float",
        protocol_slug=ProtocolSlug.POST_OP_RECOVERY,
        mode=VignetteMode.CHECKIN,
        category=VignetteCategory.INVALID_DATA,
        description="Non-integer float for SCALE question must trigger fail-safe contact_doctor.",
        answers={
            "pain_0_10": 4.5,
            "body_temp": 36.6,
            "wound_state": "clean",
            "feeling": "good",
        },
        expected_level=TriageLevel.CONTACT_DOCTOR,
        expect_fail_safe=True,
        expected_reason=ExpectedReason.INSUFFICIENT_DATA,
    )
    ev_scale = evaluate_vignette(post_op, bad_scale_vig)
    assert ev_scale.actual_level is TriageLevel.CONTACT_DOCTOR
    assert ev_scale.actual_fail_safe is True
    assert ev_scale.actual_reason == "insufficient_data"

    int_float_scale_vig = VignetteSpec(
        id="syn_int_float_scale",
        protocol_slug=ProtocolSlug.POST_OP_RECOVERY,
        mode=VignetteMode.CHECKIN,
        category=VignetteCategory.WATCH,
        description="Integer-valued float (5.0) for SCALE question stays valid.",
        answers={
            "pain_0_10": 5.0,
            "body_temp": 36.6,
            "wound_state": "clean",
            "feeling": "good",
        },
        expected_level=TriageLevel.WATCH,
        expect_fail_safe=False,
        expected_reason=ExpectedReason.RULE_MATCH,
    )
    ev_scale_ok = evaluate_vignette(post_op, int_float_scale_vig)
    assert ev_scale_ok.actual_level is TriageLevel.WATCH
    assert ev_scale_ok.actual_fail_safe is False
    assert ev_scale_ok.actual_reason == "rule_match"
