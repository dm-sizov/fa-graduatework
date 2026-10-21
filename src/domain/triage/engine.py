from __future__ import annotations

import contextlib
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TypeGuard

from domain.errors import ValidationError
from domain.protocol.schema import (
    SYSTEM_URGENT_MESSAGE_KEYS,
    AllCondition,
    AnyCondition,
    ConditionLeaf,
    ConditionNode,
    ConditionOperator,
    ConditionSource,
    NotCondition,
    TriageLevel,
    TriageRuleSpec,
    max_triage_level,
    triage_level_rank,
)

DEFAULT_TRIAGE_MESSAGE_KEYS: Mapping[TriageLevel, str] = MappingProxyType(
    {
        TriageLevel.OK: "ok_default",
        TriageLevel.WATCH: "watch_default",
        TriageLevel.CONTACT_DOCTOR: "contact_default",
        TriageLevel.URGENT: "urgent_default",
    }
)


def _is_strict_num(v: object) -> TypeGuard[int | float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(float(v))
    except OverflowError:
        return False


def _safe_equal(a: object, b: object) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if _is_strict_num(a) and _is_strict_num(b):
        return float(a) == float(b)
    if type(a) is type(b):
        return bool(a == b)
    return False


@dataclass(frozen=True, slots=True)
class ValueBound:
    min_value: float
    max_value: float

    def __post_init__(self) -> None:
        if not _is_strict_num(self.min_value) or not _is_strict_num(self.max_value):
            raise ValidationError("ValueBound min_value and max_value must be finite numbers.")
        try:
            low = float(self.min_value)
            high = float(self.max_value)
        except OverflowError as exc:
            raise ValidationError(
                "ValueBound min_value and max_value must be finite numbers."
            ) from exc
        if low >= high:
            raise ValidationError("ValueBound min_value must be < max_value.")


@dataclass(frozen=True, slots=True)
class TriageInputs:
    answers: Mapping[str, object] = field(default_factory=dict)
    metrics: Mapping[str, object] = field(default_factory=dict)
    adherence: Mapping[str, object] = field(default_factory=dict)
    flags: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TriageResult:
    level: TriageLevel
    matched_rule_codes: tuple[str, ...]
    reason: str
    message_key: str
    is_fail_safe: bool
    winning_rule_code: str | None = None


def _source_mapping(inputs: TriageInputs, source: ConditionSource) -> Mapping[str, object]:
    src: object = source
    if src is ConditionSource.ANSWER:
        return inputs.answers
    if src is ConditionSource.METRIC:
        return inputs.metrics
    if src is ConditionSource.ADHERENCE:
        return inputs.adherence
    if src is ConditionSource.FLAG:
        return inputs.flags
    raise ValueError(f"Unknown condition source: {source!r}.")


def _eval_leaf(
    leaf: ConditionLeaf,
    inputs: TriageInputs,
    invalid_keys: set[tuple[ConditionSource, str]],
) -> tuple[bool | None, bool]:
    key_ref = (leaf.source, leaf.key)
    mapping = _source_mapping(inputs, leaf.source)
    if key_ref in invalid_keys or leaf.key not in mapping:
        return (None, False)
    actual = mapping[leaf.key]
    if actual is None:
        return (None, False)
    if (isinstance(actual, float) and not math.isfinite(actual)) or (
        isinstance(actual, int) and not isinstance(actual, bool) and not _is_strict_num(actual)
    ):
        return (None, True)

    op: object = leaf.op
    if op is ConditionOperator.EQ:
        if isinstance(leaf.value, bool) and not isinstance(actual, bool):
            return (None, True)
        if isinstance(leaf.value, str) and not isinstance(actual, str):
            return (None, True)
        if (
            _is_strict_num(leaf.value)
            and not _is_strict_num(actual)
            and not isinstance(actual, bool)
        ):
            return (None, True)
        return (_safe_equal(actual, leaf.value), False)
    if op is ConditionOperator.NE:
        if isinstance(leaf.value, bool) and not isinstance(actual, bool):
            return (None, True)
        if isinstance(leaf.value, str) and not isinstance(actual, str):
            return (None, True)
        if (
            _is_strict_num(leaf.value)
            and not _is_strict_num(actual)
            and not isinstance(actual, bool)
        ):
            return (None, True)
        return (not _safe_equal(actual, leaf.value), False)
    if op is ConditionOperator.IN:
        if not isinstance(leaf.value, (tuple, list)):
            raise ValueError("Operator 'in' requires a tuple or list operand.")
        if (
            leaf.value
            and all(isinstance(item, bool) for item in leaf.value)
            and not isinstance(actual, bool)
        ):
            return (None, True)
        if (
            leaf.value
            and all(isinstance(item, str) for item in leaf.value)
            and not isinstance(actual, str)
        ):
            return (None, True)
        if (
            leaf.value
            and all(_is_strict_num(item) for item in leaf.value)
            and not _is_strict_num(actual)
            and not isinstance(actual, bool)
        ):
            return (None, True)
        return (any(_safe_equal(actual, item) for item in leaf.value), False)
    if op in (
        ConditionOperator.LT,
        ConditionOperator.LE,
        ConditionOperator.GT,
        ConditionOperator.GE,
    ):
        if not _is_strict_num(actual) or not _is_strict_num(leaf.value):
            return (None, True)
        lhs = float(actual)
        rhs = float(leaf.value)
        if op is ConditionOperator.LT:
            return (lhs < rhs, False)
        if op is ConditionOperator.LE:
            return (lhs <= rhs, False)
        if op is ConditionOperator.GT:
            return (lhs > rhs, False)
        return (lhs >= rhs, False)
    raise ValueError(f"Unknown condition operator: {leaf.op!r}.")


def _eval_node(
    node: ConditionNode,
    inputs: TriageInputs,
    invalid_keys: set[tuple[ConditionSource, str]],
) -> tuple[bool | None, bool]:
    current: object = node
    if isinstance(current, ConditionLeaf):
        return _eval_leaf(current, inputs, invalid_keys)
    if isinstance(current, AllCondition):
        had_mismatch = False
        has_false = False
        has_unknown = False
        for child in current.all:
            val, mismatch = _eval_node(child, inputs, invalid_keys)
            if mismatch:
                had_mismatch = True
            if val is False:
                has_false = True
            elif val is None:
                has_unknown = True
        if has_false:
            return (False, had_mismatch)
        if not has_unknown:
            return (True, had_mismatch)
        return (None, had_mismatch)
    if isinstance(current, AnyCondition):
        had_mismatch = False
        has_true = False
        has_unknown = False
        for child in current.any:
            val, mismatch = _eval_node(child, inputs, invalid_keys)
            if mismatch:
                had_mismatch = True
            if val is True:
                has_true = True
            elif val is None:
                has_unknown = True
        if has_true:
            return (True, had_mismatch)
        if not has_unknown:
            return (False, had_mismatch)
        return (None, had_mismatch)
    if isinstance(current, NotCondition):
        val, mismatch = _eval_node(current.not_, inputs, invalid_keys)
        return (None if val is None else not val, mismatch)
    raise ValueError(f"Unknown condition node type: {type(current).__name__}.")


def evaluate_triage(
    rules: Sequence[TriageRuleSpec],
    inputs: TriageInputs,
    *,
    required_keys: Collection[tuple[ConditionSource, str]] = (),
    value_bounds: Mapping[tuple[ConditionSource, str], ValueBound] = MappingProxyType({}),
    allowed_values: Mapping[tuple[ConditionSource, str], Collection[object]] = MappingProxyType({}),
    default_level: TriageLevel = TriageLevel.OK,
    default_message_keys: Mapping[TriageLevel, str] | None = None,
) -> TriageResult:
    try:
        resolved_defaults: dict[TriageLevel, str] = dict(DEFAULT_TRIAGE_MESSAGE_KEYS)
        if default_message_keys is not None:
            for lvl, msg_key in default_message_keys.items():
                if isinstance(lvl, TriageLevel) and isinstance(msg_key, str) and msg_key.strip():
                    resolved_defaults[lvl] = msg_key

        invalid_keys: set[tuple[ConditionSource, str]] = set()
        insufficient_data = False

        all_sources: tuple[tuple[ConditionSource, Mapping[str, object]], ...] = (
            (ConditionSource.ANSWER, inputs.answers),
            (ConditionSource.METRIC, inputs.metrics),
            (ConditionSource.ADHERENCE, inputs.adherence),
            (ConditionSource.FLAG, inputs.flags),
        )
        for src, mapping in all_sources:
            for key, val in mapping.items():
                if (isinstance(val, float) and not math.isfinite(val)) or (
                    isinstance(val, int) and not isinstance(val, bool) and not _is_strict_num(val)
                ):
                    invalid_keys.add((src, key))
                    insufficient_data = True

        for key_ref, bound in value_bounds.items():
            try:
                src, key = key_ref
                mapping = _source_mapping(inputs, src)
                if key in mapping and mapping[key] is not None:
                    val = mapping[key]
                    if not _is_strict_num(val) or not (
                        float(bound.min_value) <= float(val) <= float(bound.max_value)
                    ):
                        invalid_keys.add((src, key))
                        insufficient_data = True
            except Exception:
                insufficient_data = True
                with contextlib.suppress(TypeError):
                    invalid_keys.add(key_ref)

        for key_ref, allowed in allowed_values.items():
            try:
                src, key = key_ref
                mapping = _source_mapping(inputs, src)
                if key in mapping and mapping[key] is not None:
                    val = mapping[key]
                    if not any(_safe_equal(val, opt) for opt in allowed):
                        invalid_keys.add((src, key))
                        insufficient_data = True
            except Exception:
                insufficient_data = True
                with contextlib.suppress(TypeError):
                    invalid_keys.add(key_ref)

        for src, mapping in (
            (ConditionSource.ANSWER, inputs.answers),
            (ConditionSource.METRIC, inputs.metrics),
        ):
            if (
                "systolic_bp" in mapping
                and "diastolic_bp" in mapping
                and (src, "systolic_bp") not in invalid_keys
                and (src, "diastolic_bp") not in invalid_keys
            ):
                sys_v = mapping["systolic_bp"]
                dia_v = mapping["diastolic_bp"]
                if _is_strict_num(sys_v) and _is_strict_num(dia_v) and float(sys_v) <= float(dia_v):
                    invalid_keys.add((src, "systolic_bp"))
                    invalid_keys.add((src, "diastolic_bp"))
                    insufficient_data = True

        for key_ref in required_keys:
            try:
                src, key = key_ref
                mapping = _source_mapping(inputs, src)
                if (src, key) in invalid_keys or key not in mapping:
                    insufficient_data = True
                    continue
                val = mapping[key]
                if (
                    val is None
                    or (isinstance(val, str) and not val.strip())
                    or (
                        isinstance(val, int)
                        and not isinstance(val, bool)
                        and not _is_strict_num(val)
                    )
                ):
                    invalid_keys.add((src, key))
                    insufficient_data = True
            except Exception:
                insufficient_data = True
                with contextlib.suppress(TypeError):
                    invalid_keys.add(key_ref)

        # Кортежи совпадений: (ранг, приоритет, код, уровень, ключ_сообщения, красный_флаг)
        matched: list[tuple[int, int, str, TriageLevel, str, bool]] = []
        had_engine_error = False

        for rule in rules:
            try:
                val, type_mismatch = _eval_node(rule.when, inputs, invalid_keys)
                if type_mismatch:
                    insufficient_data = True
                if val is True:
                    is_rf: object = rule.is_red_flag
                    if not isinstance(is_rf, bool):
                        raise ValueError("Invalid rule.is_red_flag.")
                    eff_level_obj: object = TriageLevel.URGENT if is_rf else rule.level
                    if not isinstance(eff_level_obj, TriageLevel):
                        raise ValueError("Invalid rule.level.")
                    rank = triage_level_rank(eff_level_obj)
                    prio_obj: object = rule.priority
                    if isinstance(prio_obj, bool) or not isinstance(prio_obj, int):
                        raise ValueError("Invalid rule.priority.")
                    code_obj: object = rule.code
                    if not isinstance(code_obj, str) or not code_obj.strip():
                        raise ValueError("Invalid rule.code.")
                    msg_obj: object = rule.message_key
                    if not isinstance(msg_obj, str) or not msg_obj.strip():
                        raise ValueError("Invalid rule.message_key.")
                    matched.append((rank, prio_obj, code_obj, eff_level_obj, msg_obj, is_rf))
            except Exception:
                had_engine_error = True

        matched.sort(key=lambda item: (-item[0], -item[1], item[2]))
        matched_codes = tuple(item[2] for item in matched)
        fail_safe_min = (
            TriageLevel.CONTACT_DOCTOR if (had_engine_error or insufficient_data) else None
        )

        min_required = (
            max_triage_level(default_level, fail_safe_min)
            if fail_safe_min is not None
            else default_level
        )
        min_required_rank = triage_level_rank(min_required)

        if matched:
            win_rank, _, win_code, win_level, win_msg, _ = matched[0]
            if win_rank > min_required_rank:
                reason = "red_flag" if any(item[5] for item in matched) else "rule_match"
                msg = win_msg
                is_fail_safe = False
                final_level = win_level
                winning_code: str | None = win_code
            elif win_rank == min_required_rank:
                final_level = win_level
                if fail_safe_min is not None and win_rank == triage_level_rank(fail_safe_min):
                    is_fail_safe = True
                    reason = "engine_error" if had_engine_error else "rule_match"
                else:
                    is_fail_safe = False
                    reason = "red_flag" if any(item[5] for item in matched) else "rule_match"
                msg = win_msg
                winning_code = win_code
            else:
                final_level = min_required
                if fail_safe_min is not None:
                    is_fail_safe = True
                    reason = "engine_error" if had_engine_error else "insufficient_data"
                    if final_level is TriageLevel.URGENT:
                        msg = resolved_defaults.get(TriageLevel.URGENT, "urgent_default")
                    else:
                        msg = "contact_default" if had_engine_error else "contact_insufficient_data"
                else:
                    is_fail_safe = False
                    reason = "default"
                    msg = resolved_defaults[default_level]
                winning_code = None
        else:
            if fail_safe_min is not None:
                final_level = min_required
                is_fail_safe = True
                reason = "engine_error" if had_engine_error else "insufficient_data"
                if final_level is TriageLevel.URGENT:
                    msg = resolved_defaults.get(TriageLevel.URGENT, "urgent_default")
                else:
                    msg = "contact_default" if had_engine_error else "contact_insufficient_data"
                winning_code = None
            else:
                final_level = default_level
                is_fail_safe = False
                reason = "default"
                msg = resolved_defaults[default_level]
                winning_code = None

        if final_level == TriageLevel.URGENT and msg not in SYSTEM_URGENT_MESSAGE_KEYS:
            msg = "urgent_default"

        return TriageResult(
            level=final_level,
            matched_rule_codes=matched_codes,
            reason=reason,
            message_key=msg,
            is_fail_safe=is_fail_safe,
            winning_rule_code=winning_code,
        )
    except Exception:
        return TriageResult(
            level=TriageLevel.CONTACT_DOCTOR,
            matched_rule_codes=(),
            reason="engine_error",
            message_key="contact_default",
            is_fail_safe=True,
            winning_rule_code=None,
        )


__all__ = [
    "DEFAULT_TRIAGE_MESSAGE_KEYS",
    "TriageInputs",
    "TriageResult",
    "ValueBound",
    "evaluate_triage",
]
