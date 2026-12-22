"""Оценка детерминированных правил триажа на синтетических клинических виньетках."""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import math
import os
import re
import sys
import tempfile
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

import pydantic
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from domain.errors import ProtocolValidationError
from domain.protocol.schema import (
    ConditionSource,
    ProtocolSpec,
    QuestionType,
    TriageLevel,
    triage_level_rank,
)
from domain.triage.engine import TriageInputs, ValueBound, evaluate_triage
from domain.triage.red_flags import detect_red_flags
from infrastructure.protocol_files import load_protocol_file

REPO_ROOT: Path = Path(__file__).resolve().parents[1]

LEVEL_ORDER: tuple[TriageLevel, ...] = (
    TriageLevel.OK,
    TriageLevel.WATCH,
    TriageLevel.CONTACT_DOCTOR,
    TriageLevel.URGENT,
)

_VIGNETTE_ID_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_]{3,64}$")

MIN_TOTAL_VIGNETTES: int = 60
MIN_DEV_VIGNETTES: int = 42
MIN_HOLDOUT_VIGNETTES: int = 18
MAX_OVERTRIAGE_RATE: float = 0.25


class SplitName(StrEnum):
    DEV = "dev"
    HOLDOUT = "holdout"


class ProtocolSlug(StrEnum):
    POST_OP_RECOVERY = "post_op_recovery"
    HYPERTENSION_CHRONIC = "hypertension_chronic"
    ANTIBIOTIC_COURSE = "antibiotic_course"


PROTOCOL_TITLES_RU: dict[ProtocolSlug, str] = {
    ProtocolSlug.POST_OP_RECOVERY: "Послеоперационное восстановление",
    ProtocolSlug.HYPERTENSION_CHRONIC: "Контроль артериальной гипертензии",
    ProtocolSlug.ANTIBIOTIC_COURSE: "Курс антибактериальной терапии",
}

TRIAGE_LEVEL_LABELS_RU: dict[TriageLevel, str] = {
    TriageLevel.OK: "Норма",
    TriageLevel.WATCH: "Наблюдение",
    TriageLevel.CONTACT_DOCTOR: "Связь с врачом",
    TriageLevel.URGENT: "Срочно",
}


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
    """Загрузчик YAML на базе SafeLoader с запретом ключей слияния (<<) и дублей ключей."""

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
    """Собирает допустимые строковые значения для вопросов типа CHOICE из протокола."""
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
    """Проверяет целочисленность ответов типа SCALE; нецелые значения переводит в NaN."""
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
    """Выполняет оценку одной клинической виньетки по правилам протокола и красным флагам."""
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
    accuracy: float | None
    urgent_total: int
    urgent_undertriage: int
    urgent_recall: float | None
    any_undertriage: int
    overtriage_count: int
    overtriage_rate: float | None
    fail_safe_total: int
    fail_safe_passed: int
    fail_safe_rate: float | None
    confusion: dict[TriageLevel, dict[TriageLevel, int]]


def _fmt_rate(value: float | None) -> str:
    return f"{value:.4f}" if value is not None else "н/д"


def _fmt_csv_rate(value: float | None) -> str:
    return f"{value:.4f}" if value is not None else ""


def compute_split_metrics(evaluations: Sequence[VignetteEvaluation]) -> SplitMetrics:
    """Рассчитывает агрегированные метрики и матрицу несоответствий для среза виньеток."""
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

    accuracy = (exact_matches / total) if total else None
    urgent_recall = ((urgent_total - urgent_undertriage) / urgent_total) if urgent_total else None
    overtriage_rate = (overtriage_count / total) if total else None
    fail_safe_rate = (fail_safe_passed / fail_safe_total) if fail_safe_total else None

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


def evaluate_gates(
    dev_metrics: SplitMetrics,
    holdout_metrics: SplitMetrics,
    total_metrics: SplitMetrics,
) -> tuple[str, ...]:
    """Проверяет приёмочные пороги безопасности и полноты для всех срезов виньеток."""
    failures: list[str] = []
    if total_metrics.total < MIN_TOTAL_VIGNETTES:
        failures.append(f"total.total={total_metrics.total} < {MIN_TOTAL_VIGNETTES}")
    if dev_metrics.total < MIN_DEV_VIGNETTES:
        failures.append(f"dev.total={dev_metrics.total} < {MIN_DEV_VIGNETTES}")
    if holdout_metrics.total < MIN_HOLDOUT_VIGNETTES:
        failures.append(f"holdout.total={holdout_metrics.total} < {MIN_HOLDOUT_VIGNETTES}")

    for label, metrics in (
        ("dev", dev_metrics),
        ("holdout", holdout_metrics),
        ("total", total_metrics),
    ):
        if metrics.urgent_total < 1:
            failures.append(f"{label}.urgent_total={metrics.urgent_total} < 1")
        if metrics.fail_safe_total < 1:
            failures.append(f"{label}.fail_safe_total={metrics.fail_safe_total} < 1")
        if metrics.urgent_undertriage != 0:
            failures.append(f"{label}.urgent_undertriage={metrics.urgent_undertriage} != 0")
        if metrics.any_undertriage != 0:
            failures.append(f"{label}.any_undertriage={metrics.any_undertriage} != 0")
        if metrics.urgent_recall is not None and metrics.urgent_recall != 1.0:
            failures.append(f"{label}.urgent_recall={metrics.urgent_recall:.4f} != 1.0000")
        if metrics.fail_safe_rate is not None and metrics.fail_safe_rate != 1.0:
            failures.append(f"{label}.fail_safe_rate={metrics.fail_safe_rate:.4f} != 1.0000")
        if metrics.overtriage_rate is not None and metrics.overtriage_rate > MAX_OVERTRIAGE_RATE:
            failures.append(
                f"{label}.overtriage_rate={metrics.overtriage_rate:.4f} > {MAX_OVERTRIAGE_RATE:.2f}"
            )
    return tuple(failures)


def _format_confusion_markdown(title: str, metrics: SplitMetrics) -> list[str]:
    lines: list[str] = [
        f"### {title}",
        "",
        "| Ожидаемый \\ Фактический | Норма | Наблюдение | Связь с врачом | Срочно |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for expected in LEVEL_ORDER:
        row = metrics.confusion[expected]
        lines.append(
            f"| {TRIAGE_LEVEL_LABELS_RU[expected]} | {row[TriageLevel.OK]} | "
            f"{row[TriageLevel.WATCH]} | {row[TriageLevel.CONTACT_DOCTOR]} | "
            f"{row[TriageLevel.URGENT]} |"
        )
    lines.append("")
    return lines


def format_markdown_report(
    dev_metrics: SplitMetrics,
    holdout_metrics: SplitMetrics,
    total_metrics: SplitMetrics,
    protocol_metrics: dict[ProtocolSlug, SplitMetrics],
    gate_failures: Sequence[str],
) -> str:
    """Формирует Markdown-отчёт регрессионной проверки правил оценки состояния."""
    status_badge = "**Пройдено**" if not gate_failures else "**Не пройдено**"
    lines: list[str] = [
        "# Отчёт детерминированной регрессионной проверки правил оценки состояния",
        "",
        f"Итоговый статус: {status_badge}",
        "",
        (
            "Проверочный набор представляет собой детерминированный регрессионный комплект "
            "синтетических клинических виньеток, разделённый на базовый срез (`dev`) и "
            "расширенный проверочный срез (`holdout`) с перефразировками, латинскими омоглифами "
            "и конструкциями отрицания. Набор служит для контроля согласованности правил и "
            "отсутствия регрессий, а не для обучения или валидации моделей машинного обучения "
            "(исследовательский прототип, не является медицинским изделием; без реальных "
            "персональных данных)."
        ),
        "",
        "## 1. Сводные метрики",
        "",
        (
            "| Срез | Виньеток | Точных совпадений | Точность | Экстренных всего | "
            "Занижений экстренных случаев | Полнота по экстренным случаям | Занижений всего | "
            "Завышений | Доля завышений | Защитных проверок всего | "
            "Защитных проверок пройдено | Доля защитных переходов |"
        ),
        (
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | "
            "---: | ---: | ---: |"
        ),
    ]
    for label, m in (
        ("Базовый срез (dev)", dev_metrics),
        ("Расширенный проверочный срез (holdout)", holdout_metrics),
        ("Итого", total_metrics),
    ):
        lines.append(
            f"| {label} | {m.total} | {m.exact_matches} | {_fmt_rate(m.accuracy)} | "
            f"{m.urgent_total} | {m.urgent_undertriage} | {_fmt_rate(m.urgent_recall)} | "
            f"{m.any_undertriage} | {m.overtriage_count} | {_fmt_rate(m.overtriage_rate)} | "
            f"{m.fail_safe_total} | {m.fail_safe_passed} | {_fmt_rate(m.fail_safe_rate)} |"
        )

    lines.extend(
        [
            "",
            "## 2. Разбивка по протоколам",
            "",
            (
                "| Протокол | Виньеток | Точных совпадений | Точность | Экстренных всего | "
                "Занижений экстренных случаев | Доля завышений | Доля защитных переходов |"
            ),
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for slug in ProtocolSlug:
        pm = protocol_metrics[slug]
        lines.append(
            f"| {PROTOCOL_TITLES_RU[slug]} | {pm.total} | {pm.exact_matches} | "
            f"{_fmt_rate(pm.accuracy)} | {pm.urgent_total} | {pm.urgent_undertriage} | "
            f"{_fmt_rate(pm.overtriage_rate)} | {_fmt_rate(pm.fail_safe_rate)} |"
        )

    lines.extend(["", "## 3. Матрицы несоответствий", ""])
    lines.extend(_format_confusion_markdown("Базовый срез (dev)", dev_metrics))
    lines.extend(
        _format_confusion_markdown("Расширенный проверочный срез (holdout)", holdout_metrics)
    )
    lines.extend(_format_confusion_markdown("Итого", total_metrics))

    if gate_failures:
        lines.append("### Нарушения критериев проверки")
        lines.append("")
        for reason in gate_failures:
            lines.append(f"- {reason}")
        lines.append("")
    return "\n".join(lines)


def _metric_rows(split_label: str, metrics: SplitMetrics) -> list[tuple[str, str, str, str, str]]:
    return [
        ("metric", split_label, "total", "", str(metrics.total)),
        ("metric", split_label, "exact_matches", "", str(metrics.exact_matches)),
        ("metric", split_label, "accuracy", "", _fmt_csv_rate(metrics.accuracy)),
        ("metric", split_label, "urgent_total", "", str(metrics.urgent_total)),
        ("metric", split_label, "urgent_undertriage", "", str(metrics.urgent_undertriage)),
        ("metric", split_label, "urgent_recall", "", _fmt_csv_rate(metrics.urgent_recall)),
        ("metric", split_label, "any_undertriage", "", str(metrics.any_undertriage)),
        ("metric", split_label, "overtriage_count", "", str(metrics.overtriage_count)),
        ("metric", split_label, "overtriage_rate", "", _fmt_csv_rate(metrics.overtriage_rate)),
        ("metric", split_label, "fail_safe_total", "", str(metrics.fail_safe_total)),
        ("metric", split_label, "fail_safe_passed", "", str(metrics.fail_safe_passed)),
        ("metric", split_label, "fail_safe_rate", "", _fmt_csv_rate(metrics.fail_safe_rate)),
    ]


def _atomic_write_text(path: Path, content: str) -> None:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def format_csv_report(
    dev_metrics: SplitMetrics,
    holdout_metrics: SplitMetrics,
    total_metrics: SplitMetrics,
) -> str:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["record_type", "split", "key_a", "key_b", "value"])
    for split_label, metrics in (
        ("dev", dev_metrics),
        ("holdout", holdout_metrics),
        ("total", total_metrics),
    ):
        for row in _metric_rows(split_label, metrics):
            writer.writerow(row)
        for expected in LEVEL_ORDER:
            for actual in LEVEL_ORDER:
                writer.writerow(
                    [
                        "confusion",
                        split_label,
                        expected.value,
                        actual.value,
                        str(metrics.confusion[expected][actual]),
                    ]
                )
    return buf.getvalue()


def write_csv_report(
    path: Path,
    dev_metrics: SplitMetrics,
    holdout_metrics: SplitMetrics,
    total_metrics: SplitMetrics,
) -> None:
    _atomic_write_text(path, format_csv_report(dev_metrics, holdout_metrics, total_metrics))


def format_stdout_summary(
    dev_metrics: SplitMetrics,
    holdout_metrics: SplitMetrics,
    total_metrics: SplitMetrics,
    gate_failures: Sequence[str],
) -> str:
    """Формирует текстовую сводку оценки виньеток для вывода в stdout."""
    lines: list[str] = ["Triage Vignettes Evaluation Summary"]
    for label, m in (
        ("dev", dev_metrics),
        ("holdout", holdout_metrics),
        ("total", total_metrics),
    ):
        lines.append(
            f"[{label}] total={m.total} exact={m.exact_matches} accuracy={_fmt_rate(m.accuracy)} "
            f"urgent_total={m.urgent_total} urgent_undertriage={m.urgent_undertriage} "
            f"urgent_recall={_fmt_rate(m.urgent_recall)} any_undertriage={m.any_undertriage} "
            f"overtriage_count={m.overtriage_count} overtriage_rate={_fmt_rate(m.overtriage_rate)} "
            f"fail_safe={m.fail_safe_passed}/{m.fail_safe_total} "
            f"fail_safe_rate={_fmt_rate(m.fail_safe_rate)}"
        )

    for label, m in (
        ("dev", dev_metrics),
        ("holdout", holdout_metrics),
        ("total", total_metrics),
    ):
        lines.append(f"Confusion matrix ({label}) [rows=expected, cols=ok/watch/contact/urgent]:")
        for expected in LEVEL_ORDER:
            row = m.confusion[expected]
            lines.append(
                f"  {expected.value:<14s}: "
                f"ok={row[TriageLevel.OK]:<3d} "
                f"watch={row[TriageLevel.WATCH]:<3d} "
                f"contact_doctor={row[TriageLevel.CONTACT_DOCTOR]:<3d} "
                f"urgent={row[TriageLevel.URGENT]:<3d}"
            )

    if not gate_failures:
        lines.append("GATES: PASS")
    else:
        lines.append("GATES: FAIL")
        for reason in gate_failures:
            lines.append(f"  - {reason}")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class CliArgs:
    protocols_dir: Path
    vignettes_dir: Path
    output_dir: Path
    no_write: bool


def _parse_args(argv: Sequence[str] | None) -> CliArgs:
    """Разбирает аргументы командной строки скрипта проверки виньеток."""
    parser = argparse.ArgumentParser(
        description="Оценка детерминированных протоколов триажа на синтетических виньетках."
    )
    parser.add_argument(
        "--protocols-dir",
        type=Path,
        default=REPO_ROOT / "protocols",
        help="Каталог с YAML-файлами клинических протоколов.",
    )
    parser.add_argument(
        "--vignettes-dir",
        type=Path,
        default=REPO_ROOT / "tests" / "triage_vignettes",
        help="Каталог с файлами dev_vignettes.yaml и holdout_vignettes.yaml.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "reports",
        help="Каталог для сохранения отчётов vignettes_report.{md,csv}.",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Выполнить проверку и вывести сводку без записи файлов отчёта.",
    )
    ns = parser.parse_args(list(argv) if argv is not None else None)
    raw_protocols: object = getattr(ns, "protocols_dir", None)
    raw_vignettes: object = getattr(ns, "vignettes_dir", None)
    raw_output: object = getattr(ns, "output_dir", None)
    raw_no_write: object = getattr(ns, "no_write", False)

    if (
        not isinstance(raw_protocols, Path)
        or not isinstance(raw_vignettes, Path)
        or not isinstance(raw_output, Path)
        or not isinstance(raw_no_write, bool)
    ):
        raise ValueError("Invalid CLI argument types.")

    return CliArgs(
        protocols_dir=raw_protocols,
        vignettes_dir=raw_vignettes,
        output_dir=raw_output,
        no_write=raw_no_write,
    )


def _load_protocols(protocols_dir: Path) -> dict[ProtocolSlug, ProtocolSpec]:
    loaded: dict[ProtocolSlug, ProtocolSpec] = {}
    for slug in ProtocolSlug:
        path = protocols_dir / f"{slug.value}.yaml"
        protocol = load_protocol_file(path)
        if protocol.slug != slug.value:
            raise ValueError(
                f"Protocol slug mismatch in {path}: expected {slug.value!r}, got {protocol.slug!r}."
            )
        loaded[slug] = protocol
    return loaded


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parse_args(argv)
        protocols = _load_protocols(args.protocols_dir)
        dev_dataset = load_vignette_file(
            args.vignettes_dir / "dev_vignettes.yaml",
            SplitName.DEV,
        )
        holdout_dataset = load_vignette_file(
            args.vignettes_dir / "holdout_vignettes.yaml",
            SplitName.HOLDOUT,
        )

        combined_ids = [v.id for v in dev_dataset.vignettes] + [
            v.id for v in holdout_dataset.vignettes
        ]
        if len(combined_ids) != len(set(combined_ids)):
            raise ValueError("Duplicate vignette id found across dev and holdout splits.")

        dev_evals = tuple(
            evaluate_vignette(protocols[v.protocol_slug], v) for v in dev_dataset.vignettes
        )
        holdout_evals = tuple(
            evaluate_vignette(protocols[v.protocol_slug], v) for v in holdout_dataset.vignettes
        )
        total_evals = dev_evals + holdout_evals

        dev_metrics = compute_split_metrics(dev_evals)
        holdout_metrics = compute_split_metrics(holdout_evals)
        total_metrics = compute_split_metrics(total_evals)
        protocol_metrics: dict[ProtocolSlug, SplitMetrics] = {
            slug: compute_split_metrics(tuple(ev for ev in total_evals if ev.protocol_slug is slug))
            for slug in ProtocolSlug
        }

        gate_failures = evaluate_gates(dev_metrics, holdout_metrics, total_metrics)
        stdout_text = format_stdout_summary(
            dev_metrics,
            holdout_metrics,
            total_metrics,
            gate_failures,
        )

        if not args.no_write:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            md_content = format_markdown_report(
                dev_metrics,
                holdout_metrics,
                total_metrics,
                protocol_metrics,
                gate_failures,
            )
            _atomic_write_text(args.output_dir / "vignettes_report.md", md_content)
            write_csv_report(
                args.output_dir / "vignettes_report.csv",
                dev_metrics,
                holdout_metrics,
                total_metrics,
            )

        sys.stdout.write(stdout_text)
    except (OSError, ProtocolValidationError, ValueError, pydantic.ValidationError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2

    return 0 if not gate_failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
