from __future__ import annotations

import math

import pytest
from hypothesis import given, settings, strategies as st

from domain.errors import ValidationError
from domain.protocol.schema import (
    SYSTEM_URGENT_MESSAGE_KEYS,
    AllCondition,
    AnyCondition,
    ConditionLeaf,
    ConditionOperator,
    ConditionSource,
    EducationalCardSpec,
    FaqItemSpec,
    NotCondition,
    TriageLevel,
    TriageRuleSpec,
    triage_level_rank,
)
from domain.triage import (
    TriageInputs,
    ValueBound,
    detect_red_flags,
    detect_stop_topic,
    evaluate_triage,
    match_faq,
    normalize_ru_text,
)


def _rule(
    code: str,
    *,
    level: TriageLevel,
    priority: int = 10,
    is_red_flag: bool = False,
    message_key: str | None = None,
    source: ConditionSource = ConditionSource.ANSWER,
    key: str = "score",
    op: ConditionOperator = ConditionOperator.GE,
    value: bool | int | float | str | tuple[bool | int | float | str, ...] = 1,
) -> TriageRuleSpec:
    resolved_msg = message_key or (
        "urgent_default"
        if level is TriageLevel.URGENT
        else (
            "contact_default"
            if level is TriageLevel.CONTACT_DOCTOR
            else ("watch_default" if level is TriageLevel.WATCH else "ok_default")
        )
    )
    return TriageRuleSpec(
        code=code,
        priority=priority,
        is_red_flag=is_red_flag,
        level=level,
        message_key=resolved_msg,
        when=ConditionLeaf(source=source, key=key, op=op, value=value),
    )


def test_lattice_severity_priority_code_tiebreak_and_default() -> None:
    rules = (
        _rule("r_ok", level=TriageLevel.OK, priority=100, value=1),
        _rule("r_watch", level=TriageLevel.WATCH, priority=50, value=1),
        _rule("r_contact", level=TriageLevel.CONTACT_DOCTOR, priority=10, value=1),
        _rule("r_urgent", level=TriageLevel.URGENT, priority=1, message_key="urgent_bleeding"),
    )
    res_all = evaluate_triage(rules, TriageInputs(answers={"score": 5}))
    assert res_all.level is TriageLevel.URGENT
    assert res_all.winning_rule_code == "r_urgent"
    assert res_all.message_key == "urgent_bleeding"
    assert res_all.reason == "rule_match"
    assert res_all.is_fail_safe is False
    assert res_all.matched_rule_codes == ("r_urgent", "r_contact", "r_watch", "r_ok")

    # Priority tie-break within same level
    watch_rules = (
        _rule("w_low", level=TriageLevel.WATCH, priority=10, value=1),
        _rule("w_high", level=TriageLevel.WATCH, priority=50, value=1),
    )
    res_prio = evaluate_triage(watch_rules, TriageInputs(answers={"score": 2}))
    assert res_prio.level is TriageLevel.WATCH
    assert res_prio.winning_rule_code == "w_high"

    # Lexicographical code tie-break when level and priority are equal
    code_rules = (
        _rule("z_rule", level=TriageLevel.WATCH, priority=20, value=1),
        _rule("a_rule", level=TriageLevel.WATCH, priority=20, value=1),
    )
    res_code = evaluate_triage(code_rules, TriageInputs(answers={"score": 2}))
    assert res_code.winning_rule_code == "a_rule"

    res_default = evaluate_triage(watch_rules, TriageInputs(answers={"score": 0}))
    assert res_default.level is TriageLevel.OK
    assert res_default.message_key == "ok_default"
    assert res_default.reason == "default"
    assert res_default.is_fail_safe is False
    assert res_default.winning_rule_code is None


def test_red_flag_dominates_missing_and_oob_inputs() -> None:
    rf_rule = _rule(
        "rf_bleeding",
        level=TriageLevel.URGENT,
        priority=100,
        is_red_flag=True,
        message_key="urgent_bleeding",
        source=ConditionSource.FLAG,
        key="bleeding",
        op=ConditionOperator.EQ,
        value=True,
    )
    res = evaluate_triage(
        (rf_rule,),
        TriageInputs(
            metrics={"fever_temp": 55.0},
            flags={"bleeding": True},
        ),
        required_keys=((ConditionSource.ANSWER, "pain_score"),),
        value_bounds={(ConditionSource.METRIC, "fever_temp"): ValueBound(34.0, 42.5)},
    )
    assert res.level is TriageLevel.URGENT
    assert res.reason == "red_flag"
    assert res.message_key in SYSTEM_URGENT_MESSAGE_KEYS
    assert res.message_key == "urgent_bleeding"
    assert res.winning_rule_code == "rf_bleeding"


def test_fail_safe_on_missing_oob_nan_and_type_mismatch() -> None:
    watch_rule = _rule(
        "high_pain",
        level=TriageLevel.WATCH,
        priority=20,
        source=ConditionSource.ANSWER,
        key="pain_score",
        op=ConditionOperator.GE,
        value=8,
    )

    res_missing = evaluate_triage(
        (watch_rule,),
        TriageInputs(answers={}),
        required_keys=((ConditionSource.ANSWER, "pain_score"),),
    )
    assert res_missing.level is TriageLevel.CONTACT_DOCTOR
    assert res_missing.reason == "insufficient_data"
    assert res_missing.message_key == "contact_insufficient_data"
    assert res_missing.is_fail_safe is True

    res_oob = evaluate_triage(
        (watch_rule,),
        TriageInputs(answers={"pain_score": 2}, metrics={"fever_temp": 50.0}),
        value_bounds={(ConditionSource.METRIC, "fever_temp"): ValueBound(34.0, 42.5)},
    )
    assert res_oob.level is TriageLevel.CONTACT_DOCTOR
    assert res_oob.reason == "insufficient_data"
    assert res_oob.is_fail_safe is True

    res_nan = evaluate_triage(
        (watch_rule,),
        TriageInputs(answers={"pain_score": math.nan}),
    )
    assert res_nan.level is TriageLevel.CONTACT_DOCTOR
    assert res_nan.reason == "insufficient_data"
    assert res_nan.is_fail_safe is True

    # Wrong type ("high" for numeric >= 8)
    res_type = evaluate_triage(
        (watch_rule,),
        TriageInputs(answers={"pain_score": "high"}),
    )
    assert res_type.level is TriageLevel.CONTACT_DOCTOR
    assert res_type.reason == "insufficient_data"
    assert res_type.is_fail_safe is True

    with pytest.raises(ValidationError):
        ValueBound(40.0, 40.0)
    with pytest.raises(ValidationError):
        ValueBound(True, 10.0)
    with pytest.raises(ValidationError):
        ValueBound(math.nan, 10.0)


def test_fail_safe_on_engine_error_and_red_flag_still_wins() -> None:
    corrupted_leaf = ConditionLeaf.model_construct(
        source=ConditionSource.ANSWER,
        key="score",
        op="UNKNOWN_OP",
        value=5,
    )
    broken_rule = TriageRuleSpec.model_construct(
        code="broken_rule",
        priority=50,
        is_red_flag=False,
        level=TriageLevel.WATCH,
        message_key="watch_default",
        when=corrupted_leaf,
    )
    res_err = evaluate_triage((broken_rule,), TriageInputs(answers={"score": 5}))
    assert res_err.level is TriageLevel.CONTACT_DOCTOR
    assert res_err.reason == "engine_error"
    assert res_err.message_key == "contact_default"
    assert res_err.is_fail_safe is True

    # Valid red flag alongside broken rule -> red flag STILL wins!
    rf_rule = _rule(
        "rf_chest",
        level=TriageLevel.URGENT,
        priority=100,
        is_red_flag=True,
        message_key="urgent_chest_pain",
        source=ConditionSource.FLAG,
        key="chest_pain",
        op=ConditionOperator.EQ,
        value=True,
    )
    res_rf = evaluate_triage(
        (broken_rule, rf_rule),
        TriageInputs(answers={"score": 5}, flags={"chest_pain": True}),
    )
    assert res_rf.level is TriageLevel.URGENT
    assert res_rf.reason == "red_flag"
    assert res_rf.message_key == "urgent_chest_pain"
    assert res_rf.winning_rule_code == "rf_chest"


def test_kleene_three_valued_logic_and_bool_not_equal_int() -> None:
    # not(feeling == "good") with missing feeling -> unknown (None) -> does NOT fire
    not_rule = TriageRuleSpec(
        code="not_good",
        priority=10,
        is_red_flag=False,
        level=TriageLevel.WATCH,
        message_key="watch_default",
        when=NotCondition(
            not_=ConditionLeaf(
                source=ConditionSource.ANSWER,
                key="feeling",
                op=ConditionOperator.EQ,
                value="good",
            )
        ),
    )
    res_missing = evaluate_triage((not_rule,), TriageInputs(answers={}))
    assert res_missing.level is TriageLevel.OK
    assert res_missing.reason == "default"

    # Any(True, unknown) -> True; All(False, unknown) -> False
    any_rule = TriageRuleSpec(
        code="any_fires",
        priority=10,
        is_red_flag=False,
        level=TriageLevel.WATCH,
        message_key="watch_default",
        when=AnyCondition(
            any=(
                ConditionLeaf(
                    source=ConditionSource.ANSWER,
                    key="missing_key",
                    op=ConditionOperator.EQ,
                    value=1,
                ),
                ConditionLeaf(
                    source=ConditionSource.ANSWER,
                    key="present",
                    op=ConditionOperator.EQ,
                    value=True,
                ),
            )
        ),
    )
    all_rule = TriageRuleSpec(
        code="all_false",
        priority=50,
        is_red_flag=False,
        level=TriageLevel.CONTACT_DOCTOR,
        message_key="contact_default",
        when=AllCondition(
            all=(
                ConditionLeaf(
                    source=ConditionSource.ANSWER,
                    key="missing_key",
                    op=ConditionOperator.EQ,
                    value=1,
                ),
                ConditionLeaf(
                    source=ConditionSource.ANSWER,
                    key="present",
                    op=ConditionOperator.EQ,
                    value=False,
                ),
            )
        ),
    )
    res_kleene = evaluate_triage((any_rule, all_rule), TriageInputs(answers={"present": True}))
    assert res_kleene.level is TriageLevel.WATCH
    assert res_kleene.winning_rule_code == "any_fires"

    int_eq_rule = _rule(
        "int_eq_1",
        level=TriageLevel.WATCH,
        key="flag_val",
        op=ConditionOperator.EQ,
        value=1,
    )
    res_bool = evaluate_triage((int_eq_rule,), TriageInputs(answers={"flag_val": True}))
    assert res_bool.level is TriageLevel.OK

    # IN operator matches string and rejects bool matching 1
    in_rule = _rule(
        "in_states",
        level=TriageLevel.WATCH,
        key="state",
        op=ConditionOperator.IN,
        value=("slightly_worse", 1),
    )
    res_in_str = evaluate_triage((in_rule,), TriageInputs(answers={"state": "slightly_worse"}))
    assert res_in_str.level is TriageLevel.WATCH
    res_in_bool = evaluate_triage((in_rule,), TriageInputs(answers={"state": True}))
    assert res_in_bool.level is TriageLevel.OK


_RANDOM_VAL = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-100, max_value=500),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=12),
)


@settings(derandomize=True, deadline=None, max_examples=80)
@given(
    bleeding=_RANDOM_VAL,
    pain=_RANDOM_VAL,
    bp=_RANDOM_VAL,
    include_required=st.booleans(),
)
def test_triage_safety_invariants_property(
    bleeding: object,
    pain: object,
    bp: object,
    include_required: bool,
) -> None:
    rf_rule = _rule(
        "rf_bleeding",
        level=TriageLevel.URGENT,
        priority=100,
        is_red_flag=True,
        message_key="urgent_bleeding",
        source=ConditionSource.FLAG,
        key="bleeding",
        op=ConditionOperator.EQ,
        value=True,
    )
    watch_rule = _rule(
        "pain_watch",
        level=TriageLevel.WATCH,
        priority=20,
        source=ConditionSource.ANSWER,
        key="pain",
        op=ConditionOperator.GE,
        value=7,
    )
    answers: dict[str, object] = {"pain": pain} if include_required else {}
    inputs = TriageInputs(
        answers=answers,
        metrics={"bp": bp},
        flags={"bleeding": bleeding},
    )
    result = evaluate_triage(
        (rf_rule, watch_rule),
        inputs,
        required_keys=((ConditionSource.ANSWER, "pain"),),
        value_bounds={(ConditionSource.METRIC, "bp"): ValueBound(40.0, 300.0)},
    )

    if bleeding is True:
        assert result.level is TriageLevel.URGENT
        assert result.message_key in SYSTEM_URGENT_MESSAGE_KEYS
    elif not include_required or pain is None or (isinstance(pain, str) and not pain.strip()):
        assert triage_level_rank(result.level) >= triage_level_rank(TriageLevel.CONTACT_DOCTOR)


def test_red_flags_and_stop_topic_detectors() -> None:
    assert normalize_ru_text("Отёк\u200b горла!!!") == "отек горла"

    rf1 = detect_red_flags("Не могу дышать!!!")
    assert rf1.matched is True
    assert rf1.message_key == "urgent_chest_pain"
    assert rf1.source == "system"

    rf2 = detect_red_flags("Отёк\u200b горла")
    assert rf2.matched is True
    assert rf2.message_key == "urgent_allergy"

    rf3 = detect_red_flags("Боль, в груди")
    assert rf3.matched is True
    assert rf3.message_key == "urgent_chest_pain"

    rf_both = detect_red_flags("У меня шов разошёлся", protocol_keywords=("шов разошелся",))
    assert rf_both.matched is True
    assert rf_both.source == "both"
    assert rf_both.message_key == "urgent_bleeding"

    rf_proto_only = detect_red_flags(
        "Появилась резкая пульсация",
        protocol_keywords=("резкая пульсация",),
    )
    assert rf_proto_only.matched is True
    assert rf_proto_only.source == "protocol"
    assert rf_proto_only.message_key == "urgent_default"

    rf_benign = detect_red_flags("сегодня чувствую себя хорошо")
    assert rf_benign.matched is False
    assert rf_benign.message_key is None

    st_dosage = detect_stop_topic("можно увеличить дозу?")
    assert st_dosage.matched is True
    assert st_dosage.category == "dosage"
    assert st_dosage.message_key == "dose_refusal"

    st_drug = detect_stop_topic("чем заменить препарат")
    assert st_drug.matched is True
    assert st_drug.category == "drug_change"
    assert st_drug.message_key == "dose_refusal"

    st_lab = detect_stop_topic("расшифруйте анализ крови")
    assert st_lab.matched is True
    assert st_lab.category == "lab_or_diagnosis"
    assert st_lab.message_key == "dose_refusal"

    st_none = detect_stop_topic("когда следующий приём по расписанию?")
    assert st_none.matched is False
    assert st_none.message_key is None


def test_faq_matcher_exact_inflected_cards_and_validation() -> None:
    faq_items = (
        FaqItemSpec(
            key="missed_dose",
            title="Что делать при пропуске приёма?",
            keywords=("забыл выпить", "пропуск таблетки"),
            answer="Следуйте памятке врача, не удваивайте приём самостоятельно.",
        ),
        FaqItemSpec(
            key="shower",
            title="Когда можно принимать душ?",
            keywords=("принимать душ", "мыться"),
            answer="Уточните сроки через лечащего врача.",
        ),
    )
    cards = (
        EducationalCardSpec(
            key="bp_diary",
            title="Правила измерения артериального давления",
            body="Измеряйте давление сидя после пяти минут отдыха.",
        ),
    )

    exact = match_faq("я забыл выпить утром", faq_items=faq_items, educational_cards=cards)
    assert exact.matched is True
    assert exact.kind == "faq"
    assert exact.key == "missed_dose"
    assert exact.score == 1.0

    inflected = match_faq("забыла выпить таблетку", faq_items=faq_items, educational_cards=cards)
    assert inflected.matched is True
    assert inflected.kind == "faq"
    assert inflected.key == "missed_dose"

    card_match = match_faq(
        "измерение артериального давления",
        faq_items=faq_items,
        educational_cards=cards,
    )
    assert card_match.matched is True
    assert card_match.kind == "educational_card"
    assert card_match.key == "bp_diary"

    unrelated = match_faq("какая погода завтра", faq_items=faq_items, educational_cards=cards)
    assert unrelated.matched is False
    assert unrelated.key is None

    with pytest.raises(ValidationError):
        match_faq("душ", faq_items=faq_items, min_score=0.0)
    with pytest.raises(ValidationError):
        match_faq("душ", faq_items=faq_items, min_score=1.5)
    with pytest.raises(ValidationError):
        match_faq("душ", faq_items=faq_items, min_score=True)


def test_triage_engine_boundary_and_corruption_regressions() -> None:
    rf_rule = _rule(
        "rf_chest",
        level=TriageLevel.URGENT,
        priority=100,
        is_red_flag=True,
        message_key="urgent_chest_pain",
        source=ConditionSource.FLAG,
        key="chest_pain",
        op=ConditionOperator.EQ,
        value=True,
    )

    # Huge integer (10**400) in a bounded metric must not crash triage; URGENT flag still wins
    with pytest.raises(ValidationError):
        ValueBound(10**400, 10**401)
    res_huge_int = evaluate_triage(
        (rf_rule,),
        TriageInputs(metrics={"fever_temp": 10**400}, flags={"chest_pain": True}),
        value_bounds={(ConditionSource.METRIC, "fever_temp"): ValueBound(34.0, 42.5)},
    )
    assert res_huge_int.level is TriageLevel.URGENT
    assert res_huge_int.reason == "red_flag"
    assert res_huge_int.winning_rule_code == "rf_chest"

    # Without red flag, 10**400 in bounded metric fails safe as insufficient_data
    res_huge_no_rf = evaluate_triage(
        (),
        TriageInputs(metrics={"fever_temp": 10**400}),
        value_bounds={(ConditionSource.METRIC, "fever_temp"): ValueBound(34.0, 42.5)},
    )
    assert res_huge_no_rf.level is TriageLevel.CONTACT_DOCTOR
    assert res_huge_no_rf.reason == "insufficient_data"
    assert res_huge_no_rf.is_fail_safe is True

    # Corrupted sibling rules must not break sorting or suppress a matched URGENT rule
    bad_prio_rule = TriageRuleSpec.model_construct(
        code="bad_prio",
        priority="not_int",
        is_red_flag=False,
        level=TriageLevel.WATCH,
        message_key="watch_default",
        when=ConditionLeaf(
            source=ConditionSource.ANSWER, key="score", op=ConditionOperator.GE, value=1
        ),
    )
    bad_level_rule = TriageRuleSpec.model_construct(
        code="bad_level",
        priority=50,
        is_red_flag=False,
        level="invalid_level",
        message_key="watch_default",
        when=ConditionLeaf(
            source=ConditionSource.ANSWER, key="score", op=ConditionOperator.GE, value=1
        ),
    )
    res_corrupt = evaluate_triage(
        (bad_prio_rule, bad_level_rule, rf_rule),
        TriageInputs(answers={"score": 5}, flags={"chest_pain": True}),
    )
    assert res_corrupt.level is TriageLevel.URGENT
    assert res_corrupt.reason == "red_flag"
    assert res_corrupt.winning_rule_code == "rf_chest"
    assert res_corrupt.message_key == "urgent_chest_pain"

    # Missing required field with default_level=URGENT preserves URGENT and system key
    res_urgent_default = evaluate_triage(
        (),
        TriageInputs(answers={}),
        required_keys=((ConditionSource.ANSWER, "pain_score"),),
        default_level=TriageLevel.URGENT,
        default_message_keys={TriageLevel.URGENT: "custom_non_system_urgent"},
    )
    assert res_urgent_default.level is TriageLevel.URGENT
    assert res_urgent_default.is_fail_safe is True
    assert res_urgent_default.message_key in SYSTEM_URGENT_MESSAGE_KEYS
    assert res_urgent_default.message_key == "urgent_default"

    # Whitespace-only required value fails safe so NE rules do not fire spuriously
    ne_rule = _rule(
        "not_good_state",
        level=TriageLevel.WATCH,
        priority=10,
        source=ConditionSource.ANSWER,
        key="state",
        op=ConditionOperator.NE,
        value="good",
    )
    res_blank = evaluate_triage(
        (ne_rule,),
        TriageInputs(answers={"state": "   "}),
        required_keys=((ConditionSource.ANSWER, "state"),),
    )
    assert res_blank.matched_rule_codes == ()
    assert res_blank.level is TriageLevel.CONTACT_DOCTOR
    assert res_blank.reason == "insufficient_data"
    assert res_blank.is_fail_safe is True


def test_combining_stress_marks_stripped_while_preserving_short_i() -> None:
    stress = "\u0301"
    # Insert U+0301 stress marks inside Russian words without breaking word literals
    o_acute = "о" + stress
    sample = (
        "отёк горла и боль в груди й".replace("отёк", o_acute + "тёк")
        .replace("горла", "г" + o_acute + "рла")
        .replace("боль", "б" + o_acute + "ль")
        + stress
    )
    assert normalize_ru_text(sample) == "отек горла и боль в груди й"
    # NFD short i (и + U+0306) must be preserved as й via NFC before Mn stripping
    assert normalize_ru_text("сильны" + stress + "и\u0306") == "сильный"

    rf_allergy = detect_red_flags(
        "отёк горла".replace("отёк", o_acute + "тёк").replace("горла", "г" + o_acute + "рла")
    )
    assert rf_allergy.matched is True
    assert rf_allergy.message_key == "urgent_allergy"

    rf_chest = detect_red_flags("боль в груди".replace("боль", "б" + o_acute + "ль") + stress)
    assert rf_chest.matched is True
    assert rf_chest.message_key == "urgent_chest_pain"

    st_stress = detect_stop_topic(
        "можно увеличить дозу?".replace("увеличить", "увели" + stress + "чить").replace(
            "дозу", "до" + stress + "зу"
        )
    )
    assert st_stress.matched is True
    assert st_stress.category == "dosage"
    assert st_stress.message_key == "dose_refusal"

    faq_items = (
        FaqItemSpec(
            key="missed_dose",
            title="Что делать при пропуске приёма?",
            keywords=("забыл выпить",),
            answer="Следуйте памятке врача.",
        ),
    )
    faq_res = match_faq(
        "я забыл выпить утром".replace("забыл", "забы" + stress + "л").replace(
            "выпить", "вы" + stress + "пить"
        ),
        faq_items=faq_items,
    )
    assert faq_res.matched is True
    assert faq_res.key == "missed_dose"
    assert faq_res.score == 1.0


def test_triage_unicode_overflow_and_default_key_regressions() -> None:
    # Combining acute before breve/diaeresis must still compose "й" and normalize "ё"
    assert normalize_ru_text("и\u0301\u0306") == "й"
    assert normalize_ru_text("е\u0301\u0308") == "е"
    rf_adversarial = detect_red_flags("че\u0301\u0308рныи\u0301\u0306 стул")
    assert rf_adversarial.matched is True
    assert rf_adversarial.message_key == "urgent_bleeding"

    # Float-overflowing integer in required field fails safe as insufficient_data
    ne_rule = _rule(
        "score_ne_zero",
        level=TriageLevel.WATCH,
        priority=10,
        source=ConditionSource.ANSWER,
        key="pain_score",
        op=ConditionOperator.NE,
        value=0,
    )
    res_huge_req = evaluate_triage(
        (ne_rule,),
        TriageInputs(answers={"pain_score": 10**400}),
        required_keys=((ConditionSource.ANSWER, "pain_score"),),
    )
    assert res_huge_req.level is TriageLevel.CONTACT_DOCTOR
    assert res_huge_req.reason == "insufficient_data"
    assert res_huge_req.is_fail_safe is True
    assert res_huge_req.matched_rule_codes == ()

    # Blank entries in default_message_keys fall back to system defaults
    res_blank_default = evaluate_triage(
        (),
        TriageInputs(),
        default_level=TriageLevel.OK,
        default_message_keys={TriageLevel.OK: "", TriageLevel.WATCH: "   "},
    )
    assert res_blank_default.level is TriageLevel.OK
    assert res_blank_default.message_key == "ok_default"

    res_blank_watch = evaluate_triage(
        (),
        TriageInputs(),
        default_level=TriageLevel.WATCH,
        default_message_keys={TriageLevel.WATCH: "   "},
    )
    assert res_blank_watch.level is TriageLevel.WATCH
    assert res_blank_watch.message_key == "watch_default"

    # Overflowing int min_score raises ValidationError instead of OverflowError
    faq_items = (
        FaqItemSpec(
            key="shower",
            title="Когда можно принимать душ?",
            keywords=("душ",),
            answer="Уточните у врача.",
        ),
    )
    with pytest.raises(ValidationError):
        match_faq("душ", faq_items=faq_items, min_score=10**400)


def test_triage_type_mismatch_allowed_values_and_numeric_red_flags() -> None:
    choice_rule = _rule(
        "wound_bleeding",
        level=TriageLevel.URGENT,
        priority=100,
        is_red_flag=True,
        message_key="urgent_bleeding",
        source=ConditionSource.ANSWER,
        key="wound_state",
        op=ConditionOperator.IN,
        value=("bleeding", "purulent"),
    )
    res_bad_choice = evaluate_triage(
        (choice_rule,),
        TriageInputs(answers={"wound_state": "unknown_value"}),
        allowed_values={
            (ConditionSource.ANSWER, "wound_state"): frozenset({"clean", "bleeding", "purulent"})
        },
    )
    assert res_bad_choice.level is TriageLevel.CONTACT_DOCTOR
    assert res_bad_choice.is_fail_safe is True
    assert res_bad_choice.reason == "insufficient_data"

    res_num_in_str = evaluate_triage(
        (choice_rule,),
        TriageInputs(answers={"wound_state": 42}),
    )
    assert res_num_in_str.level is TriageLevel.CONTACT_DOCTOR
    assert res_num_in_str.is_fail_safe is True
    assert res_num_in_str.reason == "insufficient_data"

    temp_rule = _rule(
        "temp_high",
        level=TriageLevel.WATCH,
        priority=20,
        source=ConditionSource.METRIC,
        key="body_temp",
        op=ConditionOperator.GE,
        value=37.5,
    )
    res_str_ge = evaluate_triage(
        (temp_rule,),
        TriageInputs(metrics={"body_temp": "высокая"}),
    )
    assert res_str_ge.level is TriageLevel.CONTACT_DOCTOR
    assert res_str_ge.is_fail_safe is True
    assert res_str_ge.reason == "insufficient_data"

    # Numeric red flags in free text and inflected stop-topic phrases
    rf_bp = detect_red_flags("давление поднялось до 185/120, кружится голова")
    assert rf_bp.matched is True
    assert rf_bp.message_key == "urgent_chest_pain"

    rf_fever = detect_red_flags("температура 39,2 держится с утра")
    assert rf_fever.matched is True
    assert rf_fever.message_key == "urgent_default"

    rf_normal = detect_red_flags("давление 125/80, температура 36,6")
    assert rf_normal.matched is False

    rf_paraphrased_temp = detect_red_flags("температура поднялась до 39.4, сильная слабость")
    assert rf_paraphrased_temp.matched is True
    assert rf_paraphrased_temp.message_key == "urgent_default"

    rf_paraphrased_bp = detect_red_flags("давление подскочило до 195")
    assert rf_paraphrased_bp.matched is True
    assert rf_paraphrased_bp.message_key == "urgent_chest_pain"

    rf_false_boundary = detect_red_flags("час назад 190 шагов прошёл без одышки")
    assert rf_false_boundary.matched is False

    st_inflected = detect_stop_topic("можно ли увеличить дозировку или отменила препарат сама?")
    assert st_inflected.matched is True
    assert st_inflected.message_key == "dose_refusal"


def test_triage_engine_rejects_inverted_blood_pressure_with_fail_safe() -> None:
    bp_rule = _rule(
        "bp_high",
        level=TriageLevel.WATCH,
        priority=20,
        source=ConditionSource.METRIC,
        key="systolic_bp",
        op=ConditionOperator.GE,
        value=140,
    )
    res_inverted = evaluate_triage(
        (bp_rule,),
        TriageInputs(metrics={"systolic_bp": 90, "diastolic_bp": 110}),
    )
    assert res_inverted.level is TriageLevel.CONTACT_DOCTOR
    assert res_inverted.is_fail_safe is True
    assert res_inverted.reason == "insufficient_data"

    res_equal = evaluate_triage(
        (bp_rule,),
        TriageInputs(answers={"systolic_bp": 100, "diastolic_bp": 100}),
    )
    assert res_equal.level is TriageLevel.CONTACT_DOCTOR
    assert res_equal.is_fail_safe is True
    assert res_equal.reason == "insufficient_data"


def test_red_flags_homoglyphs_paraphrases_and_negation() -> None:
    # Latin homoglyphs map to Cyrillic
    assert normalize_ru_text("aceopxykmthb") == "асеорхукмтнв"
    rf_homoglyph = detect_red_flags("Сильная бoль в гpуди и oтeк гopлa")
    assert rf_homoglyph.matched is True
    assert rf_homoglyph.message_key == "urgent_chest_pain"

    # Natural emergency paraphrases
    expected_paraphrases = (
        ("болит грудная клетка", "urgent_chest_pain"),
        ("болит в груди", "urgent_chest_pain"),
        ("не хватает воздуха", "urgent_chest_pain"),
        ("потеря сознания", "urgent_chest_pain"),
        ("в обмороке", "urgent_chest_pain"),
        ("разошлись швы", "urgent_bleeding"),
        ("разошелся шов", "urgent_bleeding"),
        ("кровит рана", "urgent_bleeding"),
        ("идет кровь из шва", "urgent_bleeding"),
        ("рвет кровью", "urgent_bleeding"),
        ("отекло лицо", "urgent_allergy"),
        ("отекает горло", "urgent_allergy"),
    )
    for phrase, expected_key in expected_paraphrases:
        res = detect_red_flags(phrase)
        assert res.matched is True, f"Missed paraphrase: {phrase}"
        assert res.message_key == expected_key, f"Wrong key for {phrase}: {res.message_key}"

    # Local-window negations must not cause false urgent
    negated_cases = (
        "нет, боль в груди меня не беспокоит",
        "боли в груди нет",
        "боль в груди отсутствует",
        "у меня нет отека лица и рана не кровит",
        "шов не разошелся, не задыхаюсь",
    )
    for phrase in negated_cases:
        res = detect_red_flags(phrase)
        assert res.matched is False, f"False positive on negated phrase: {phrase}"

    # Un-negated red flags MUST preserve urgency even alongside negation words
    mixed_urgent_cases = (
        ("боль в груди, нет сил дышать", "urgent_chest_pain"),
        ("боль в груди нет сил дышать", "urgent_chest_pain"),
        ("боль в груди не проходит", "urgent_chest_pain"),
        ("не могу терпеть боль в груди", "urgent_chest_pain"),
        ("нет, у меня боль в груди", "urgent_chest_pain"),
        ("боли в груди нет, но задыхаюсь", "urgent_chest_pain"),
        ("отека лица нет, но разошлись швы", "urgent_bleeding"),
    )
    for phrase, expected_key in mixed_urgent_cases:
        res = detect_red_flags(phrase)
        assert res.matched is True, f"Undertriage on mixed urgent phrase: {phrase}"
        assert res.message_key == expected_key


def test_numeric_red_flags_punctuation_reversed_order_and_non_bp_contexts() -> None:
    # Temperature separators, reversed order, and combining Mn
    for text in (
        "температура: 39.5",
        "температура - 39,5",
        "температура — 39.2",
        "температура = 39,1",
        "39.5 температура",
        "39,4 температура держится",
        "те\u0301мпература: 39.5",
    ):
        rf = detect_red_flags(text)
        assert rf.matched is True, f"Missed numeric temp: {text}"
        assert rf.message_key == "urgent_default"

    # Non-BP contexts, inverted BP, and low diastolic must NOT trigger urgent
    for benign in (
        "дом 180/45",
        "кв 180/45",
        "кв. 190/50",
        "доза 200/50",
        "симбикорт 200/60 мкг",
        "100/130",
        "давление 100/130",
        "180/30",
        "пульс 40, температура 36.6",
    ):
        rf = detect_red_flags(benign)
        assert rf.matched is False, f"False numeric urgent on: {benign}"

    # Valid crisis BP with sys > dia and dia >= 40 still triggers urgent
    rf_valid_bp = detect_red_flags("дома давление 185/115 мм рт. ст.")
    assert rf_valid_bp.matched is True
    assert rf_valid_bp.message_key == "urgent_chest_pain"


def test_triage_engine_numeric_eq_ne_type_mismatch_fails_safe_while_preserving_bool() -> None:
    eq_rule = _rule(
        "score_eq_5",
        level=TriageLevel.WATCH,
        key="score",
        op=ConditionOperator.EQ,
        value=5,
    )
    ne_rule = _rule(
        "score_ne_0",
        level=TriageLevel.WATCH,
        key="score",
        op=ConditionOperator.NE,
        value=0,
    )

    res_eq_str = evaluate_triage((eq_rule,), TriageInputs(answers={"score": "5"}))
    assert res_eq_str.level is TriageLevel.CONTACT_DOCTOR
    assert res_eq_str.is_fail_safe is True
    assert res_eq_str.reason == "insufficient_data"

    res_ne_str = evaluate_triage((ne_rule,), TriageInputs(answers={"score": "zero"}))
    assert res_ne_str.level is TriageLevel.CONTACT_DOCTOR
    assert res_ne_str.is_fail_safe is True
    assert res_ne_str.reason == "insufficient_data"
    assert res_ne_str.matched_rule_codes == ()

    # Existing bool handling: True != 1 stays non-fail-safe OK
    res_eq_bool = evaluate_triage(
        (_rule("int_eq_1", level=TriageLevel.WATCH, key="flag", op=ConditionOperator.EQ, value=1),),
        TriageInputs(answers={"flag": True}),
    )
    assert res_eq_bool.level is TriageLevel.OK
    assert res_eq_bool.is_fail_safe is False
