from __future__ import annotations

import copy
import math
from datetime import date, datetime
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings, strategies as st

from domain.errors import ProtocolValidationError
from domain.protocol import (
    MAX_CONDITION_DEPTH,
    SYSTEM_URGENT_MESSAGE_KEYS,
    TRIAGE_LEVEL_RANK,
    AllCondition,
    AnyCondition,
    ConditionLeaf,
    ConditionOperator,
    ConditionSource,
    NotCondition,
    PlanItemKind,
    ProtocolSpec,
    QuestionType,
    TriageLevel,
    condition_depth,
    loader as loader_module,
    max_triage_level,
    parse_protocol_dict,
    parse_protocol_yaml,
    triage_level_rank,
)
from i18n.loader import REQUIRED_URGENT_KEYS
from infrastructure.protocol_files import load_protocol_file


def _base_remind_policy() -> dict[str, object]:
    return {
        "repeat_count": 2,
        "repeat_every_min": 15,
        "max_snoozes": 2,
        "snooze_minutes": 15,
    }


def _base_escalation_policy() -> dict[str, object]:
    return {
        "consecutive_misses": 3,
        "rate_threshold": 0.7,
        "rate_window_days": 7,
    }


def _post_op_recovery_dict() -> dict[str, object]:
    return {
        "slug": "post_op_recovery",
        "version": "1.0.0",
        "title": "Послеоперационное восстановление (демо)",
        "specialty": "surgery",
        "is_illustrative": True,
        "disclaimer": "Иллюстративный пример протокола, не является клинической рекомендацией.",
        "default_timezone": "Europe/Moscow",
        "plan_items": [
            {
                "key": "morning_dressing",
                "kind": "procedure",
                "title": "Утренняя перевязка",
                "instructions": "Выполнить обработку согласно памятке врача.",
                "schedule": {
                    "times": ["09:00", "21:00"],
                    "days_of_week": [1, 2, 3, 4, 5, 6, 7],
                    "duration_days": 14,
                    "start_on": "2026-05-01",
                    "end_on": "2026-05-14",
                },
                "window_minutes": 60,
                "remind_policy": _base_remind_policy(),
                "escalation_policy": _base_escalation_policy(),
            }
        ],
        "checkins": [
            {
                "slug": "daily_post_op",
                "title": "Ежедневный опрос после операции",
                "schedule": {"times": ["19:00"]},
                "questions": [
                    {
                        "id": "pain_score",
                        "type": "scale",
                        "text": "Оцените боль от 0 до 10",
                        "required": True,
                        "min": 0,
                        "max": 10,
                    },
                    {
                        "id": "bleeding",
                        "type": "bool",
                        "text": "Есть ли кровотечение из раны?",
                        "required": True,
                    },
                    {
                        "id": "wound_state",
                        "type": "choice",
                        "text": "Состояние повязки",
                        "required": True,
                        "options": [
                            {"value": "clean", "label": "Чистая и сухая"},
                            {"value": "wet", "label": "Промокла"},
                        ],
                    },
                ],
            }
        ],
        "metrics": [
            {
                "key": "body_temp",
                "title": "Температура тела",
                "unit": "C",
                "min_value": 34.0,
                "max_value": 42.5,
                "schedule": {"times": ["08:00", "20:00"]},
            }
        ],
        "triage_default_level": "ok",
        "triage_rules": [
            {
                "code": "rf_bleeding",
                "priority": 100,
                "is_red_flag": True,
                "level": "urgent",
                "message_key": "urgent_bleeding",
                "when": {
                    "source": "answer",
                    "key": "bleeding",
                    "op": "==",
                    "value": True,
                },
            },
            {
                "code": "high_pain_watch",
                "priority": 20,
                "is_red_flag": False,
                "level": "watch",
                "message_key": "watch_default",
                "when": {
                    "all": [
                        {"source": "answer", "key": "pain_score", "op": ">=", "value": 5},
                        {
                            "not": {
                                "source": "answer",
                                "key": "wound_state",
                                "op": "in",
                                "value": ["wet"],
                            }
                        },
                    ]
                },
            },
        ],
        "red_flag_keywords": ["сильное кровотечение", "потеря сознания"],
        "faq": [
            {
                "key": "shower",
                "title": "Когда можно принимать душ?",
                "keywords": ["душ", "мыться", "вода"],
                "answer": "Уточните сроки через лечащего врача по памятке.",
            }
        ],
        "educational_cards": [
            {
                "key": "hygiene_basics",
                "title": "Уход за повязкой",
                "body": "Поддерживайте повязку сухой и чистой.",
                "keywords": ["повязка", "гигиена"],
            }
        ],
    }


def _hypertension_chronic_dict() -> dict[str, object]:
    return {
        "slug": "hypertension_chronic",
        "version": "1.2.0-beta.1",
        "title": "Контроль артериального давления (демо)",
        "specialty": "cardiology",
        "is_illustrative": True,
        "disclaimer": "Иллюстративный пример, не является клинической рекомендацией.",
        "default_timezone": "Europe/Moscow",
        "plan_items": [
            {
                "key": "bp_measurement",
                "kind": "measurement",
                "title": "Измерение АД",
                "instructions": "Измерить давление в покое сидя.",
                "schedule": {"times": ["08:00", "20:00"]},
                "window_minutes": 120,
                "remind_policy": _base_remind_policy(),
                "escalation_policy": _base_escalation_policy(),
            }
        ],
        "metrics": [
            {
                "key": "bp_systolic",
                "title": "Систолическое АД",
                "unit": "mmHg",
                "min_value": 50,
                "max_value": 300,
            }
        ],
        "triage_rules": [
            {
                "code": "bp_crisis",
                "priority": 100,
                "is_red_flag": True,
                "level": "urgent",
                "message_key": "urgent_chest_pain",
                "when": {
                    "any": [
                        {"source": "metric", "key": "bp_systolic", "op": ">=", "value": 180},
                        {"source": "flag", "key": "chest_pain", "op": "==", "value": True},
                    ]
                },
            }
        ],
    }


def _antibiotic_course_dict() -> dict[str, object]:
    return {
        "slug": "antibiotic_course",
        "version": "0.1.0",
        "title": "Антибактериальная терапия (демо)",
        "specialty": "therapy",
        "is_illustrative": True,
        "disclaimer": "Иллюстративный пример, не является клинической рекомендацией.",
        "default_timezone": "America/New_York",
        "plan_items": [
            {
                "key": "abx_intake",
                "kind": "medication",
                "title": "Плановый приём препарата",
                "instructions": "Принимать каждые 12 часов по назначению врача.",
                "schedule": {
                    "interval_hours": 12,
                    "anchor_time": "08:00",
                    "duration_days": 7,
                },
                "window_minutes": 90,
                "remind_policy": _base_remind_policy(),
                "escalation_policy": _base_escalation_policy(),
            }
        ],
    }


def _nested_not_condition(depth: int) -> dict[str, object]:
    node: dict[str, object] = {
        "source": "flag",
        "key": "red_flag",
        "op": "==",
        "value": True,
    }
    for _ in range(depth):
        node = {"not": node}
    return node


def test_valid_protocol_archetypes_yaml_file_and_depth_4(tmp_path: Path) -> None:
    post_op = parse_protocol_dict(_post_op_recovery_dict())
    assert isinstance(post_op, ProtocolSpec)
    assert post_op.slug == "post_op_recovery"
    assert post_op.plan_items[0].kind is PlanItemKind.PROCEDURE

    htn_yaml = yaml.safe_dump(_hypertension_chronic_dict(), allow_unicode=True, sort_keys=False)
    htn = parse_protocol_yaml(htn_yaml)
    assert htn.slug == "hypertension_chronic"
    assert htn.metrics[0].key == "bp_systolic"

    abx_yaml = yaml.safe_dump(_antibiotic_course_dict(), allow_unicode=True, sort_keys=False)
    abx_path = tmp_path / "antibiotic_course.yaml"
    abx_path.write_text(abx_yaml, encoding="utf-8")
    abx = load_protocol_file(abx_path)
    assert abx.plan_items[0].schedule.interval_hours == 12
    assert abx.plan_items[0].schedule.anchor_time == "08:00"

    # Condition depth exactly equal to MAX_CONDITION_DEPTH (4) must pass.
    data = _post_op_recovery_dict()
    data["triage_rules"] = [
        {
            "code": "depth_four",
            "priority": 10,
            "is_red_flag": False,
            "level": "watch",
            "message_key": "watch_default",
            "when": _nested_not_condition(MAX_CONDITION_DEPTH),
        }
    ]
    parsed = parse_protocol_dict(data)
    assert condition_depth(parsed.triage_rules[0].when) == MAX_CONDITION_DEPTH

    # Verify rank helpers and condition_depth directly on AST nodes.
    assert triage_level_rank(TriageLevel.OK) == 0
    assert TRIAGE_LEVEL_RANK[TriageLevel.URGENT] == 3
    assert max_triage_level(TriageLevel.WATCH, TriageLevel.CONTACT_DOCTOR) is (
        TriageLevel.CONTACT_DOCTOR
    )
    assert max_triage_level(TriageLevel.URGENT, TriageLevel.OK) is TriageLevel.URGENT
    leaf = ConditionLeaf(
        source=ConditionSource.ANSWER,
        key="k",
        op=ConditionOperator.EQ,
        value=1,
    )
    assert condition_depth(leaf) == 0
    assert condition_depth(AllCondition(all=(AnyCondition(any=(NotCondition(not_=leaf),)),))) == 3


def test_system_urgent_message_keys_parity_with_i18n() -> None:

    assert SYSTEM_URGENT_MESSAGE_KEYS == REQUIRED_URGENT_KEYS


def _mutate_protocol(case: str) -> dict[str, object]:
    data = copy.deepcopy(_post_op_recovery_dict())
    plan_items = data["plan_items"]
    assert isinstance(plan_items, list)
    first_item = plan_items[0]
    assert isinstance(first_item, dict)

    if case == "red_flag_watch_level":
        data["triage_rules"] = [
            {
                "code": "bad_rf",
                "priority": 100,
                "is_red_flag": True,
                "level": "watch",
                "message_key": "watch_default",
                "when": {"source": "flag", "key": "f", "op": "==", "value": True},
            }
        ]
    elif case == "urgent_non_system_key":
        data["triage_rules"] = [
            {
                "code": "bad_urgent_key",
                "priority": 100,
                "is_red_flag": False,
                "level": "urgent",
                "message_key": "custom_urgent",
                "when": {"source": "flag", "key": "f", "op": "==", "value": True},
            }
        ]
    elif case == "condition_depth_5":
        data["triage_rules"] = [
            {
                "code": "too_deep",
                "priority": 10,
                "is_red_flag": False,
                "level": "watch",
                "message_key": "watch_default",
                "when": _nested_not_condition(5),
            }
        ]
    elif case == "repeat_ge_window":
        first_item["window_minutes"] = 30
        first_item["remind_policy"] = {
            "repeat_count": 1,
            "repeat_every_min": 30,
            "max_snoozes": 1,
            "snooze_minutes": 10,
        }
    elif case == "snooze_ge_window":
        first_item["window_minutes"] = 30
        first_item["remind_policy"] = {
            "repeat_count": 1,
            "repeat_every_min": 10,
            "max_snoozes": 1,
            "snooze_minutes": 30,
        }
    elif case == "metric_min_ge_max":
        data["metrics"] = [
            {
                "key": "temp",
                "title": "Temp",
                "unit": "C",
                "min_value": 40.0,
                "max_value": 40.0,
            }
        ]
    elif case == "bool_in_window_minutes":
        first_item["window_minutes"] = True
    elif case == "bool_in_min_value":
        data["metrics"] = [
            {
                "key": "temp",
                "title": "Temp",
                "unit": "C",
                "min_value": False,
                "max_value": 40.0,
            }
        ]
    elif case == "nan_metric_bound":
        data["metrics"] = [
            {
                "key": "temp",
                "title": "Temp",
                "unit": "C",
                "min_value": math.nan,
                "max_value": 40.0,
            }
        ]
    elif case == "inf_metric_bound":
        data["metrics"] = [
            {
                "key": "temp",
                "title": "Temp",
                "unit": "C",
                "min_value": 10.0,
                "max_value": math.inf,
            }
        ]
    elif case == "dup_plan_item_key":
        dup = copy.deepcopy(first_item)
        dup["title"] = "Другая процедура"
        plan_items.append(dup)
    elif case == "dup_plan_item_title":
        dup = copy.deepcopy(first_item)
        dup["key"] = "evening_dressing"
        dup["title"] = "  утренняя перевязка  "
        plan_items.append(dup)
    elif case == "dup_checkin_slug":
        checkins = data["checkins"]
        assert isinstance(checkins, list)
        checkins.append(copy.deepcopy(checkins[0]))
    elif case == "dup_question_id":
        checkins = data["checkins"]
        assert isinstance(checkins, list)
        first_checkin = checkins[0]
        assert isinstance(first_checkin, dict)
        questions = first_checkin["questions"]
        assert isinstance(questions, list)
        questions.append(copy.deepcopy(questions[0]))
    elif case == "dup_metric_key":
        metrics = data["metrics"]
        assert isinstance(metrics, list)
        metrics.append(copy.deepcopy(metrics[0]))
    elif case == "dup_triage_rule_code":
        rules = data["triage_rules"]
        assert isinstance(rules, list)
        rules.append(copy.deepcopy(rules[0]))
    elif case == "dup_faq_key":
        faq = data["faq"]
        assert isinstance(faq, list)
        faq.append(copy.deepcopy(faq[0]))
    elif case == "dup_educational_card_key":
        cards = data["educational_cards"]
        assert isinstance(cards, list)
        cards.append(copy.deepcopy(cards[0]))
    elif case == "extra_unknown_field":
        data["unexpected_top_field"] = "forbidden"
    elif case == "invalid_timezone":
        data["default_timezone"] = "Mars/Phobos"
    elif case == "schedule_both_times_and_interval":
        first_item["schedule"] = {
            "times": ["09:00"],
            "interval_hours": 12,
            "anchor_time": "09:00",
        }
    elif case == "schedule_neither_times_nor_interval":
        first_item["schedule"] = {"days_of_week": [1, 2, 3]}
    elif case == "schedule_start_after_end":
        first_item["schedule"] = {
            "times": ["09:00"],
            "start_on": "2026-06-10",
            "end_on": "2026-06-01",
        }
    elif case == "choice_too_few_options":
        data["checkins"] = [
            {
                "slug": "chk_bad",
                "title": "Bad choice",
                "schedule": {"times": ["10:00"]},
                "questions": [
                    {
                        "id": "q1",
                        "type": "choice",
                        "text": "Pick one",
                        "options": [{"value": "only", "label": "Only"}],
                    }
                ],
            }
        ]
    elif case == "bool_question_with_min":
        data["checkins"] = [
            {
                "slug": "chk_bool",
                "title": "Bad bool",
                "schedule": {"times": ["10:00"]},
                "questions": [
                    {
                        "id": "q1",
                        "type": "bool",
                        "text": "Flag?",
                        "min": 0,
                    }
                ],
            }
        ]
    elif case == "text_question_with_min":
        data["checkins"] = [
            {
                "slug": "chk_text_min",
                "title": "Bad text",
                "schedule": {"times": ["10:00"]},
                "questions": [
                    {
                        "id": "q_note",
                        "type": "text",
                        "text": "Comment?",
                        "min": 0,
                    }
                ],
            }
        ]
    elif case == "text_question_with_max":
        data["checkins"] = [
            {
                "slug": "chk_text_max",
                "title": "Bad text",
                "schedule": {"times": ["10:00"]},
                "questions": [
                    {
                        "id": "q_note",
                        "type": "text",
                        "text": "Comment?",
                        "max": 100,
                    }
                ],
            }
        ]
    elif case == "text_question_with_options":
        data["checkins"] = [
            {
                "slug": "chk_text_opts",
                "title": "Bad text",
                "schedule": {"times": ["10:00"]},
                "questions": [
                    {
                        "id": "q_note",
                        "type": "text",
                        "text": "Comment?",
                        "options": [
                            {"value": "a", "label": "A"},
                            {"value": "b", "label": "B"},
                        ],
                    }
                ],
            }
        ]
    elif case == "scale_non_integer_bounds":
        data["checkins"] = [
            {
                "slug": "chk_scale",
                "title": "Bad scale",
                "schedule": {"times": ["10:00"]},
                "questions": [
                    {
                        "id": "q1",
                        "type": "scale",
                        "text": "Scale?",
                        "min": 0.5,
                        "max": 10,
                    }
                ],
            }
        ]
    elif case == "condition_lt_with_bool":
        data["triage_rules"] = [
            {
                "code": "bad_op_val",
                "priority": 10,
                "is_red_flag": False,
                "level": "watch",
                "message_key": "watch_default",
                "when": {"source": "metric", "key": "bp", "op": "<", "value": True},
            }
        ]
    elif case == "condition_in_with_scalar":
        data["triage_rules"] = [
            {
                "code": "bad_in",
                "priority": 10,
                "is_red_flag": False,
                "level": "watch",
                "message_key": "watch_default",
                "when": {"source": "answer", "key": "state", "op": "in", "value": "wet"},
            }
        ]
    elif case == "condition_eq_with_list":
        data["triage_rules"] = [
            {
                "code": "bad_eq",
                "priority": 10,
                "is_red_flag": False,
                "level": "watch",
                "message_key": "watch_default",
                "when": {"source": "answer", "key": "state", "op": "==", "value": ["wet"]},
            }
        ]
    elif case == "metric_bound_huge_int_overflow":
        data["metrics"] = [
            {
                "key": "temp",
                "title": "Temp",
                "unit": "C",
                "min_value": 0,
                "max_value": 10**400,
            }
        ]
    elif case == "condition_ge_huge_int_overflow":
        data["triage_rules"] = [
            {
                "code": "huge_leaf",
                "priority": 10,
                "is_red_flag": False,
                "level": "watch",
                "message_key": "watch_default",
                "when": {"source": "metric", "key": "bp", "op": ">=", "value": 10**400},
            }
        ]
    elif case == "condition_eq_huge_int_overflow":
        data["triage_rules"] = [
            {
                "code": "huge_eq_leaf",
                "priority": 10,
                "is_red_flag": False,
                "level": "watch",
                "message_key": "watch_default",
                "when": {"source": "metric", "key": "bp", "op": "==", "value": 10**400},
            }
        ]
    elif case == "schedule_start_on_epoch_zero":
        first_item["schedule"] = {"times": ["09:00"], "start_on": 0}
    elif case == "schedule_end_on_epoch_float":
        first_item["schedule"] = {"times": ["09:00"], "end_on": 86400.0}
    elif case == "schedule_start_on_str_zero":
        first_item["schedule"] = {"times": ["09:00"], "start_on": "0"}
    elif case == "schedule_start_on_str_epoch":
        first_item["schedule"] = {"times": ["09:00"], "start_on": "86400"}
    elif case == "schedule_start_on_str_neg_epoch":
        first_item["schedule"] = {"times": ["09:00"], "start_on": "-86400"}
    elif case == "schedule_end_on_str_float":
        first_item["schedule"] = {"times": ["09:00"], "end_on": "0.0"}
    elif case == "schedule_start_on_bytes":
        first_item["schedule"] = {"times": ["09:00"], "start_on": b"2026-05-01"}
    elif case == "schedule_start_on_bool":
        first_item["schedule"] = {"times": ["09:00"], "start_on": True}
    elif case == "schedule_start_on_invalid_calendar":
        first_item["schedule"] = {"times": ["09:00"], "start_on": "2026-02-30"}
    elif case == "schedule_start_on_datetime":
        first_item["schedule"] = {"times": ["09:00"], "start_on": datetime(2026, 5, 1, 0, 0)}
    else:
        raise AssertionError(f"Unknown test case: {case}")
    return data


@pytest.mark.parametrize(
    "case",
    [
        "red_flag_watch_level",
        "urgent_non_system_key",
        "condition_depth_5",
        "repeat_ge_window",
        "snooze_ge_window",
        "metric_min_ge_max",
        "bool_in_window_minutes",
        "bool_in_min_value",
        "nan_metric_bound",
        "inf_metric_bound",
        "dup_plan_item_key",
        "dup_plan_item_title",
        "dup_checkin_slug",
        "dup_question_id",
        "dup_metric_key",
        "dup_triage_rule_code",
        "dup_faq_key",
        "dup_educational_card_key",
        "extra_unknown_field",
        "invalid_timezone",
        "schedule_both_times_and_interval",
        "schedule_neither_times_nor_interval",
        "schedule_start_after_end",
        "choice_too_few_options",
        "bool_question_with_min",
        "text_question_with_min",
        "text_question_with_max",
        "text_question_with_options",
        "scale_non_integer_bounds",
        "condition_lt_with_bool",
        "condition_in_with_scalar",
        "condition_eq_with_list",
        "metric_bound_huge_int_overflow",
        "condition_ge_huge_int_overflow",
        "condition_eq_huge_int_overflow",
        "schedule_start_on_epoch_zero",
        "schedule_end_on_epoch_float",
        "schedule_start_on_str_zero",
        "schedule_start_on_str_epoch",
        "schedule_start_on_str_neg_epoch",
        "schedule_end_on_str_float",
        "schedule_start_on_bytes",
        "schedule_start_on_bool",
        "schedule_start_on_invalid_calendar",
        "schedule_start_on_datetime",
    ],
)
def test_invalid_protocol_schemas_fail_closed(case: str) -> None:
    payload = _mutate_protocol(case)
    with pytest.raises(ProtocolValidationError):
        parse_protocol_dict(payload)


def test_schedule_spec_accepts_exact_date_and_iso_string() -> None:
    data = _post_op_recovery_dict()
    plan_items = data["plan_items"]
    assert isinstance(plan_items, list)
    first_item = plan_items[0]
    assert isinstance(first_item, dict)
    first_item["schedule"] = {
        "times": ["09:00"],
        "start_on": date(2026, 5, 1),
        "end_on": "2026-05-14",
    }
    parsed = parse_protocol_dict(data)
    assert parsed.plan_items[0].schedule.start_on == date(2026, 5, 1)
    assert parsed.plan_items[0].schedule.end_on == date(2026, 5, 14)


def test_yaml_loader_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dup_yaml = "slug: post_op_recovery\nslug: duplicate_slug\n"
    with pytest.raises(ProtocolValidationError):
        parse_protocol_yaml(dup_yaml)

    merge_yaml = "base: &b\n  slug: post_op_recovery\n<<: *b\n"
    with pytest.raises(ProtocolValidationError):
        parse_protocol_yaml(merge_yaml)

    with pytest.raises(ProtocolValidationError):
        parse_protocol_yaml("slug: [unclosed")

    with pytest.raises(ProtocolValidationError):
        parse_protocol_yaml("- a\n- b\n")

    with pytest.raises(ProtocolValidationError):
        parse_protocol_yaml("   \n  ")

    with pytest.raises(ProtocolValidationError):
        parse_protocol_yaml("123: value\n")

    with pytest.raises(ProtocolValidationError):
        load_protocol_file(tmp_path / "does_not_exist.yaml")

    bad_utf8 = tmp_path / "bad_utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(ProtocolValidationError):
        load_protocol_file(bad_utf8)

    def _raise_recursion(_self: object) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(loader_module._UniqueKeySafeLoader, "get_single_data", _raise_recursion)
    with pytest.raises(ProtocolValidationError):
        parse_protocol_yaml("slug: post_op_recovery\n")


@settings(derandomize=True, deadline=None, max_examples=50)
@given(
    window_minutes=st.integers(min_value=15, max_value=720),
    repeat_every_min=st.integers(min_value=5, max_value=120),
    snooze_minutes=st.integers(min_value=5, max_value=60),
)
def test_protocol_window_vs_remind_policy_property(
    window_minutes: int,
    repeat_every_min: int,
    snooze_minutes: int,
) -> None:
    data = _antibiotic_course_dict()
    plan_items = data["plan_items"]
    assert isinstance(plan_items, list)
    item = plan_items[0]
    assert isinstance(item, dict)
    item["window_minutes"] = window_minutes
    item["remind_policy"] = {
        "repeat_count": 2,
        "repeat_every_min": repeat_every_min,
        "max_snoozes": 2,
        "snooze_minutes": snooze_minutes,
    }

    should_pass = repeat_every_min < window_minutes and snooze_minutes < window_minutes
    if should_pass:
        spec = parse_protocol_dict(data)
        assert spec.plan_items[0].window_minutes == window_minutes
    else:
        with pytest.raises(ProtocolValidationError):
            parse_protocol_dict(data)


def test_question_type_text_valid_and_required_flag() -> None:
    data = _post_op_recovery_dict()
    checkins = data["checkins"]
    assert isinstance(checkins, list)
    first_checkin = checkins[0]
    assert isinstance(first_checkin, dict)
    questions = first_checkin["questions"]
    assert isinstance(questions, list)
    questions.append(
        {
            "id": "symptoms_note",
            "type": "text",
            "text": "Опишите самочувствие своими словами",
            "required": False,
        }
    )

    spec = parse_protocol_dict(data)
    text_q = spec.checkins[0].questions[-1]
    assert text_q.type is QuestionType.TEXT
    assert text_q.required is False
    assert text_q.min is None
    assert text_q.max is None
    assert text_q.options is None


def test_protocol_rejects_cross_checkin_duplicate_question_id_and_unknown_rule_keys() -> None:
    data_dup = _post_op_recovery_dict()
    checkins = data_dup["checkins"]
    assert isinstance(checkins, list)
    second_checkin = copy.deepcopy(checkins[0])
    assert isinstance(second_checkin, dict)
    second_checkin["slug"] = "second_checkin"
    second_checkin["title"] = "Дополнительный опрос"
    checkins.append(second_checkin)
    with pytest.raises(ProtocolValidationError):
        parse_protocol_dict(data_dup)

    data_unknown_ans = _post_op_recovery_dict()
    data_unknown_ans["triage_rules"] = [
        {
            "code": "bad_answer_ref",
            "priority": 10,
            "is_red_flag": False,
            "level": "watch",
            "message_key": "watch_default",
            "when": {"source": "answer", "key": "nonexistent_question", "op": ">=", "value": 1},
        }
    ]
    with pytest.raises(ProtocolValidationError):
        parse_protocol_dict(data_unknown_ans)

    data_unknown_metric = _post_op_recovery_dict()
    data_unknown_metric["triage_rules"] = [
        {
            "code": "bad_metric_ref",
            "priority": 10,
            "is_red_flag": False,
            "level": "watch",
            "message_key": "watch_default",
            "when": {"source": "metric", "key": "nonexistent_metric", "op": ">=", "value": 1},
        }
    ]
    with pytest.raises(ProtocolValidationError):
        parse_protocol_dict(data_unknown_metric)
