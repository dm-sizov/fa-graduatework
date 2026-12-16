from __future__ import annotations

import math

import pytest

from domain.errors import ValidationError
from domain.llm import validate_llm_output


def test_valid_russian_output_with_allowed_numbers_and_drugs_passes() -> None:
    source = (
        "Интервал приёма по памятке составляет 12 часов. "
        "При вопросах о препарате обратитесь к лечащему врачу."
    )
    output = (
        "По памятке интервал составляет 12 часов, рекомендуемый перерыв 1,5 часа после еды. "
        "Приём ибупрофена обсуждайте с лечащим врачом."
    )
    res = validate_llm_output(
        output,
        allowed_numbers=(1.5,),
        allowed_drug_names=("Ибупрофен",),
        source_text=source,
    )
    assert res.ok is True
    assert res.violations == ()


@pytest.mark.parametrize(
    ("output", "expected_code"),
    [
        ("", "empty_output"),
        ("     ", "empty_output"),
        ("Коротко.", "too_short"),
        ("а" * 1201, "too_long"),
        ("Take the medicine as prescribed by your doctor.", "non_cyrillic_output"),
        (
            "Следуйте памятке врача, примите через 500 минут после завтрака.",
            "unauthorized_number",
        ),
        (
            "Следуйте памятке врача, интервал составляет 1,5 часа между приёмами.",
            "unauthorized_number",
        ),
        (
            "Следуйте памятке врача, используйте \u00bd стакана воды для запивания.",
            "unauthorized_number",
        ),
        (
            "Следуйте памятке врача, это этап \u2161 программы наблюдения пациента.",
            "unauthorized_number",
        ),
        (
            "Примите 2 таблетки перед сном согласно вашей памятке наблюдения.",
            "unauthorized_dose_unit",
        ),
        (
            "Рекомендуется 500 мг после еды согласно вашему плану наблюдения.",
            "unauthorized_dose_unit",
        ),
        (
            "Для облегчения состояния добавьте аспирин и сообщите лечащему врачу.",
            "unauthorized_drug_name",
        ),
        (
            "При усилении боли увеличьте дозу и понаблюдайте за самочувствием.",
            "forbidden_clinical_imperative",
        ),
        (
            "При усилении боли увеличьте\u200b дозу и понаблюдайте за самочувствием.",
            "forbidden_clinical_imperative",
        ),
        (
            "Ситуация обычная, не вызывайте скорую и спокойно отдыхайте дома.",
            "forbidden_clinical_imperative",
        ),
    ],
)
def test_invalid_llm_outputs_return_expected_violations(
    output: str,
    expected_code: str,
) -> None:
    res = validate_llm_output(output)
    assert res.ok is False
    assert expected_code in res.violations


def test_validator_config_validation_errors() -> None:
    valid_text = "Пожалуйста, следуйте памятке вашего лечащего врача."
    with pytest.raises(ValidationError):
        validate_llm_output(valid_text, min_len=0)
    with pytest.raises(ValidationError):
        validate_llm_output(valid_text, min_len=True)
    with pytest.raises(ValidationError):
        validate_llm_output(valid_text, min_len=50, max_len=40)
    with pytest.raises(ValidationError):
        validate_llm_output(valid_text, allowed_numbers=(True,))
    with pytest.raises(ValidationError):
        validate_llm_output(valid_text, allowed_numbers=(math.nan,))
    with pytest.raises(ValidationError):
        validate_llm_output(valid_text, allowed_numbers=("not_a_number",))
    with pytest.raises(ValidationError):
        validate_llm_output(valid_text, allowed_numbers=("1e999999999",))


def test_validator_obfuscation_drug_and_numeric_regressions() -> None:
    # Невидимые Cf-символы не должны обходить проверки пустого и слишком короткого ответа
    res_cf_only = validate_llm_output("\u200b" * 30)
    assert res_cf_only.ok is False
    assert "empty_output" in res_cf_only.violations

    res_cf_padded = validate_llm_output("Коротко." + "\u200b" * 30)
    assert res_cf_padded.ok is False
    assert "too_short" in res_cf_padded.violations

    # Дефисное написание препарата («но-шпу») должно блокироваться как неразрешенное лекарство
    res_noshpa = validate_llm_output(
        "При спазме примите но-шпу и свяжитесь со своим лечащим врачом."
    )
    assert res_noshpa.ok is False
    assert "unauthorized_drug_name" in res_noshpa.violations

    # Однобуквенный элемент в allowed_drug_names не должен работать как подстановочный шаблон
    res_wildcard = validate_llm_output(
        "Для облегчения состояния добавьте аспирин и варфарин по памятке.",
        allowed_drug_names=("А",),
    )
    assert res_wildcard.ok is False
    assert "unauthorized_drug_name" in res_wildcard.violations

    # Запрещённая рекомендация по терапии блокируется даже при совпадении подстроки в источнике
    res_neg_strip = validate_llm_output(
        "Если боль усиливается, увеличьте дозу и отдохните дома.",
        source_text="Никогда не увеличьте дозу самостоятельно без консультации врача.",
    )
    assert res_neg_strip.ok is False
    assert "forbidden_clinical_imperative" in res_neg_strip.violations

    # Знаки ударения U+0301 не должны обходить проверки препаратов и запрещённых рекомендаций
    stress = "\u0301"
    res_stress_drug = validate_llm_output(
        "Для облегчения состояния добавьте аспирин и сообщите врачу.".replace(
            "аспирин", f"аспири{stress}н"
        )
    )
    assert res_stress_drug.ok is False
    assert "unauthorized_drug_name" in res_stress_drug.violations

    res_stress_imp = validate_llm_output(
        "При усилении боли увеличьте дозу и понаблюдайте дома.".replace(
            "увеличьте", "увели" + stress + "чьте"
        ).replace("дозу", "до" + stress + "зу")
    )
    assert res_stress_imp.ok is False
    assert "forbidden_clinical_imperative" in res_stress_imp.violations

    # Переполняющее число в ответе помечается как unauthorized_number без падения парсера
    res_overflow_out = validate_llm_output(
        "Следуйте памятке врача и повторите 1e999999999 раз за день."
    )
    assert res_overflow_out.ok is False
    assert "unauthorized_number" in res_overflow_out.violations

    # ASCII-дроби, экспоненциальная запись, диапазоны и пробельные разделители тысяч
    res_frac = validate_llm_output(
        "Следуйте памятке врача и примите 1/2 стакана воды после еды.",
        allowed_numbers=(1, 2),
        source_text="Приём 1 раз через 2 часа после завтрака.",
    )
    assert res_frac.ok is False
    assert "unauthorized_number" in res_frac.violations

    res_sci = validate_llm_output(
        "Следуйте памятке врача, интервал составляет 1e2 минут после еды.",
        allowed_numbers=(1, 2),
    )
    assert res_sci.ok is False
    assert "unauthorized_number" in res_sci.violations

    res_range = validate_llm_output(
        "Следуйте памятке врача, перерыв составляет 1-2 часа после еды.",
        allowed_numbers=(1, 2),
    )
    assert res_range.ok is False
    assert "unauthorized_number" in res_range.violations

    res_en_dash_range = validate_llm_output(
        "Следуйте памятке врача, перерыв составляет 1\u20132 часа после еды.",
        allowed_numbers=(1, 2),
    )
    assert res_en_dash_range.ok is False
    assert "unauthorized_number" in res_en_dash_range.violations

    res_thousands = validate_llm_output(
        "Следуйте памятке врача, выпейте 1 000 мл воды в течение дня.",
        allowed_numbers=(1, 0),
    )
    assert res_thousands.ok is False
    assert "unauthorized_number" in res_thousands.violations

    res_nbsp_thousands = validate_llm_output(
        "Следуйте памятке врача, интервал 1\u00a0000 минут не требуется.",
        allowed_numbers=(1, 0),
    )
    assert res_nbsp_thousands.ok is False
    assert "unauthorized_number" in res_nbsp_thousands.violations

    # Защита от обхода проверок дозировок и корректная канонизация допустимых форматов
    res_dose_frac = validate_llm_output(
        "По памятке принимайте 1/2 таблетки утром после завтрака.",
        source_text="По памятке принимайте 2 таблетки утром после завтрака.",
        allowed_numbers=(1, 2),
    )
    assert res_dose_frac.ok is False
    assert "unauthorized_dose_unit" in res_dose_frac.violations
    assert "unauthorized_number" in res_dose_frac.violations

    res_dose_range = validate_llm_output(
        "По памятке принимайте 1-2 таблетки утром после завтрака.",
        source_text="По памятке принимайте 1 раз, 2 таблетки утром после завтрака.",
    )
    assert res_dose_range.ok is False
    assert "unauthorized_dose_unit" in res_dose_range.violations
    assert "unauthorized_number" in res_dose_range.violations

    res_dose_sci = validate_llm_output(
        "По памятке принимайте 1e2 мг утром после завтрака.",
        source_text="Приём 1 раз через 2 часа.",
    )
    assert res_dose_sci.ok is False
    assert "unauthorized_dose_unit" in res_dose_sci.violations
    assert "unauthorized_number" in res_dose_sci.violations

    res_glued = validate_llm_output(
        "По памятке принимайте по2таблетки утром после завтрака.",
        source_text="Принимайте 2 раза утром после завтрака.",
    )
    assert res_glued.ok is False
    assert "unauthorized_dose_unit" in res_glued.violations

    res_benign_canon = validate_llm_output(
        "По памятке примите 500мг и 1 таблетку после еды, соблюдая режим.",
        source_text="По памятке принимайте 500 мг по 1 таблетке после еды.",
    )
    assert res_benign_canon.ok is True
    assert res_benign_canon.violations == ()


def test_validator_fractions_dates_signs_and_underflow_regressions() -> None:
    # Перенос строки никогда не должен склеивать два числа в разряд тысяч
    res_nl_benign = validate_llm_output(
        "Этап 1\n500 мг принимайте после завтрака по памятке врача.",
        source_text="Этап 1. Дозировка 500 мг по памятке врача.",
    )
    assert res_nl_benign.ok is True
    assert res_nl_benign.violations == ()

    res_nl_vs_1500 = validate_llm_output(
        "Этап 1\n500 мг принимайте после завтрака по памятке врача.",
        source_text="По памятке 1 500 мг после завтрака.",
    )
    assert res_nl_vs_1500.ok is False
    assert "unauthorized_dose_unit" in res_nl_vs_1500.violations

    res_nnbsp_thousands = validate_llm_output(
        "По памятке выпейте 1\u202f500 мл воды в течение дня.",
        source_text="По памятке выпейте 1 500 мл воды в течение дня.",
    )
    assert res_nnbsp_thousands.ok is True
    assert res_nnbsp_thousands.violations == ()

    # Смешанные дроби (ASCII-слэш, Unicode fraction slash и вульгарные дроби)
    res_mixed_frac_bypass = validate_llm_output(
        "По памятке примите 1 1/2 таблетки утром после еды.",
        source_text="По памятке принимайте 1/2 таблетки 1 раз в день.",
    )
    assert res_mixed_frac_bypass.ok is False
    assert "unauthorized_number" in res_mixed_frac_bypass.violations
    assert "unauthorized_dose_unit" in res_mixed_frac_bypass.violations

    res_mixed_uslash_bypass = validate_llm_output(
        "По памятке примите 1 1\u20442 таблетки утром после еды.",
        source_text="По памятке принимайте 1/2 таблетки 1 раз в день.",
    )
    assert res_mixed_uslash_bypass.ok is False
    assert "unauthorized_number" in res_mixed_uslash_bypass.violations
    assert "unauthorized_dose_unit" in res_mixed_uslash_bypass.violations

    res_mixed_uslash_match = validate_llm_output(
        "По памятке примите 1 1\u20442 таблетки утром после еды.",
        source_text="По памятке примите 1 1/2 таблетки утром после еды.",
    )
    assert res_mixed_uslash_match.ok is True
    assert res_mixed_uslash_match.violations == ()

    res_mixed_zero_den = validate_llm_output(
        "По памятке примите 1 1/0 таблетки утром после еды.",
        source_text="По памятке 1 таблетка 0 раз.",
    )
    assert res_mixed_zero_den.ok is False
    assert "unauthorized_number" in res_mixed_zero_den.violations
    assert "unauthorized_dose_unit" in res_mixed_zero_den.violations

    res_mixed_vulgar_bypass = validate_llm_output(
        "По памятке примите 1\u00bd таблетки утром после еды.",
        source_text="По памятке принимайте 1/2 таблетки 1 раз в день.",
    )
    assert res_mixed_vulgar_bypass.ok is False
    assert "unauthorized_number" in res_mixed_vulgar_bypass.violations
    assert "unauthorized_dose_unit" in res_mixed_vulgar_bypass.violations

    res_mixed_vulgar_match = validate_llm_output(
        "По памятке примите 1 \u00bd таблетки утром после еды.",
        source_text="По памятке принимайте 1,5 таблетки утром после еды.",
    )
    assert res_mixed_vulgar_match.ok is True
    assert res_mixed_vulgar_match.violations == ()

    res_mixed_vulgar_no_leak = validate_llm_output(
        "По памятке примите 0,5 таблетки утром после еды.",
        source_text="По памятке принимайте 1\u00bd таблетки утром после еды.",
    )
    assert res_mixed_vulgar_no_leak.ok is False
    assert "unauthorized_number" in res_mixed_vulgar_no_leak.violations

    # Десятичные дроби без ведущего нуля (.5 / ,5) и пунктуационные разделители перед единицами дозы
    res_dot_decimal = validate_llm_output(
        "По памятке принимайте .5 таблетки утром после еды.",
        source_text="По памятке 5 таблеток в упаковке.",
    )
    assert res_dot_decimal.ok is False
    assert "unauthorized_number" in res_dot_decimal.violations
    assert "unauthorized_dose_unit" in res_dot_decimal.violations

    res_comma_decimal = validate_llm_output(
        "По памятке принимайте ,5 мг утром после еды.",
        source_text="По памятке 5 мг вечером.",
    )
    assert res_comma_decimal.ok is False
    assert "unauthorized_number" in res_comma_decimal.violations
    assert "unauthorized_dose_unit" in res_comma_decimal.violations

    for sep_text in (
        "По памятке принимайте 500-мг утром после завтрака.",
        "По памятке принимайте 2-таблетки утром после завтрака.",
        "По памятке принимайте 2.таблетки утром после завтрака.",
        "По памятке принимайте 2 (таблетки) утром после завтрака.",
    ):
        res_sep = validate_llm_output(
            sep_text,
            source_text="Интервал 500 минут, 2 раза в день.",
        )
        assert res_sep.ok is False, sep_text
        assert "unauthorized_dose_unit" in res_sep.violations, sep_text

    # Даты, время суток, цепочки через дефис/слэш и номера скорой помощи 103/112
    res_date_leak = validate_llm_output(
        "Следуйте памятке врача, показатель 12.05 не требует действий.",
        source_text="Дата визита 12.05.2026 указана в памятке врача.",
    )
    assert res_date_leak.ok is False
    assert "unauthorized_number" in res_date_leak.violations

    res_date_same = validate_llm_output(
        "Контрольный визит запланирован на 2026-05-12 по памятке врача.",
        source_text="Дата контрольного визита: 2026-05-12.",
    )
    assert res_date_same.ok is True
    assert res_date_same.violations == ()

    res_time_range_ok = validate_llm_output(
        "Принимайте препарат в окно 09:00-10:00 согласно памятке врача.",
        source_text="Принимайте препарат с 09:00 до 10:00 по памятке.",
    )
    assert res_time_range_ok.ok is True
    assert res_time_range_ok.violations == ()

    res_time_no_range_leak = validate_llm_output(
        "Перерыв составляет 0-10 часов согласно памятке врача.",
        source_text="Принимайте препарат в окно 09:00-10:00 по памятке.",
    )
    assert res_time_no_range_leak.ok is False
    assert "unauthorized_number" in res_time_no_range_leak.violations

    res_chain_dash = validate_llm_output(
        "По памятке принимайте 1-2-3 таблетки утром после еды.",
        source_text="По памятке принимайте 1-2 таблетки, 3 раза в день.",
    )
    assert res_chain_dash.ok is False
    assert "unauthorized_number" in res_chain_dash.violations
    assert "unauthorized_dose_unit" in res_chain_dash.violations

    res_chain_slash = validate_llm_output(
        "Следуйте памятке врача, график 1/2/3 дня после визита.",
        source_text="График 1/2 дня, 3 раза в неделю.",
    )
    assert res_chain_slash.ok is False
    assert "unauthorized_number" in res_chain_slash.violations

    res_103_112_a = validate_llm_output(
        "При ухудшении срочно вызовите скорую 103 или 112.",
        source_text="При угрозе вызовите скорую 103/112 немедленно.",
    )
    assert res_103_112_a.ok is True
    assert res_103_112_a.violations == ()

    res_103_112_b = validate_llm_output(
        "При ухудшении срочно вызовите скорую 103/112 без промедления.",
        source_text="При угрозе вызовите скорую 103 или 112 немедленно.",
    )
    assert res_103_112_b.ok is True
    assert res_103_112_b.violations == ()

    res_103_112_dose = validate_llm_output(
        "По памятке примите 103/112 мг после еды вечером.",
        source_text="Вызовите скорую 103 или 112 немедленно.",
    )
    assert res_103_112_dose.ok is False
    assert "unauthorized_number" in res_103_112_dose.violations
    assert "unauthorized_dose_unit" in res_103_112_dose.violations

    res_unicode_slash_dash = validate_llm_output(
        "Перерыв 1\u22122 часа и доля 1\u20442 стакана воды по памятке.",
        source_text="Перерыв 1-2 часа и доля 1/2 стакана воды.",
    )
    assert res_unicode_slash_dash.ok is True
    assert res_unicode_slash_dash.violations == ()

    # Отрицательные числа через ASCII-минус и Unicode-минус U+2212
    res_neg_allowed = validate_llm_output(
        "Храните упаковку при температуре -5 градусов согласно памятке.",
        allowed_numbers=(-5,),
    )
    assert res_neg_allowed.ok is True
    assert res_neg_allowed.violations == ()

    res_unicode_minus_allowed = validate_llm_output(
        "Храните упаковку при температуре \u22125 градусов согласно памятке.",
        allowed_numbers=(-5,),
    )
    assert res_unicode_minus_allowed.ok is True
    assert res_unicode_minus_allowed.violations == ()

    res_neg_rejected = validate_llm_output(
        "Храните упаковку при температуре -5 градусов согласно памятке.",
        source_text="Храните упаковку при температуре 5 градусов.",
    )
    assert res_neg_rejected.ok is False
    assert "unauthorized_number" in res_neg_rejected.violations

    res_neg_dose_rejected = validate_llm_output(
        "По памятке принимайте -5 мг после еды вечером.",
        source_text="Храните при температуре -5 градусов. Доза 5 мг.",
    )
    assert res_neg_dose_rejected.ok is False
    assert "unauthorized_dose_unit" in res_neg_dose_rejected.violations

    # Перехват decimal.Underflow: 1e-999999999 не должен схлопываться в ноль
    with pytest.raises(ValidationError):
        validate_llm_output(
            "Пожалуйста, следуйте памятке вашего лечащего врача.",
            allowed_numbers=("1e-999999999",),
        )

    res_underflow = validate_llm_output(
        "Следуйте памятке врача, порог 1e-999999999 не применяется.",
        allowed_numbers=(0,),
    )
    assert res_underflow.ok is False
    assert "unauthorized_number" in res_underflow.violations

    # Граница начала слова для основ препаратов («можно шприц» не равно «но шп»)
    res_syringe = validate_llm_output(
        "Для промывания можно шприц использовать согласно памятке врача."
    )
    assert res_syringe.ok is True
    assert res_syringe.violations == ()

    res_noshpa_nom = validate_llm_output(
        "При спазме примите но-шпа и свяжитесь со своим лечащим врачом."
    )
    assert res_noshpa_nom.ok is False
    assert "unauthorized_drug_name" in res_noshpa_nom.violations


def test_validator_whitespace_combo_doses_and_multidot_regressions() -> None:
    # Табуляция и перенос строки между числом и единицей измерения всё равно считаются дозировкой
    res_tab_dose = validate_llm_output(
        "По памятке принимайте 500\tмг утром после завтрака.",
        source_text="Интервал 500 минут после завтрака.",
    )
    assert res_tab_dose.ok is False
    assert "unauthorized_dose_unit" in res_tab_dose.violations

    res_nl_dose = validate_llm_output(
        "По памятке принимайте 2\nтаблетки утром после завтрака.",
        source_text="Интервал 2 часа после завтрака.",
    )
    assert res_nl_dose.ok is False
    assert "unauthorized_dose_unit" in res_nl_dose.violations

    # Комбинированные дозировки из десятичных дробей и смешанные вульгарные дроби
    res_combo_pill = validate_llm_output(
        "По памятке принимайте 2,5/5 мг утром после завтрака.",
        source_text="По памятке принимайте 5 мг утром, перерыв 2,5 часа.",
    )
    assert res_combo_pill.ok is False
    assert "unauthorized_number" in res_combo_pill.violations
    assert "unauthorized_dose_unit" in res_combo_pill.violations

    res_combo_pill_match = validate_llm_output(
        "По памятке принимайте 2.5/5 мг утром после завтрака.",
        source_text="По памятке принимайте 2,5/5 мг утром после завтрака.",
    )
    assert res_combo_pill_match.ok is True
    assert res_combo_pill_match.violations == ()

    res_dec_frac = validate_llm_output(
        "По памятке принимайте 1,5/2 таблетки утром после еды.",
        source_text="По памятке принимайте 2 таблетки, интервал 1,5 часа.",
    )
    assert res_dec_frac.ok is False
    assert "unauthorized_number" in res_dec_frac.violations
    assert "unauthorized_dose_unit" in res_dec_frac.violations

    res_dec_vulgar = validate_llm_output(
        "По памятке принимайте 1,5\u00bd таблетки утром после еды.",
        source_text="По памятке принимайте 0,5 таблетки, интервал 1,5 часа.",
    )
    assert res_dec_vulgar.ok is False
    assert "unauthorized_number" in res_dec_vulgar.violations
    assert "unauthorized_dose_unit" in res_dec_vulgar.violations

    # Многоточечная числовая цепочка отклоняется, но реальная дата «12.05.2026» допускается
    res_multidot = validate_llm_output(
        "По памятке принимайте 1.2.500 мг утром после завтрака.",
        source_text="Пункт 1.2. Интервал 500 минут после завтрака.",
    )
    assert res_multidot.ok is False
    assert "unauthorized_number" in res_multidot.violations
    assert "unauthorized_dose_unit" in res_multidot.violations

    res_date_year = validate_llm_output(
        "Следующий контрольный визит назначен на 12.05.2026 г. в поликлинике.",
        source_text="Контрольный визит назначен на 12.05.2026 в поликлинике.",
    )
    assert res_date_year.ok is True
    assert res_date_year.violations == ()


def test_validator_blocks_latin_drug_stems_and_verbal_dosages() -> None:
    res_latin = validate_llm_output(
        "При боли вы можете принять ibuprofen согласно общей инструкции для пациентов."
    )
    assert res_latin.ok is False
    assert "unauthorized_drug_name" in res_latin.violations

    res_verbal = validate_llm_output(
        "Примите две таблетки утром после завтрака и свяжитесь со своим лечащим врачом."
    )
    assert res_verbal.ok is False
    assert "unauthorized_dose_unit" in res_verbal.violations

    res_half = validate_llm_output(
        "Примите полтаблетки перед сном и запишите показатели в дневник самоконтроля."
    )
    assert res_half.ok is False
    assert "unauthorized_dose_unit" in res_half.violations


def test_def015_homoglyphs_rf_trade_drugs_polovinka_and_clinical_patterns() -> None:
    # Омоглифы латиницы в названиях препаратов, дозировках и запрещённых указаниях
    res_homoglyph_drug = validate_llm_output(
        "Для облегчения состояния добавьте aспиpин и сообщите лечащему врачу."
    )
    assert res_homoglyph_drug.ok is False
    assert "unauthorized_drug_name" in res_homoglyph_drug.violations

    res_homoglyph_concor = validate_llm_output(
        "При учащённом пульсе примите кoнкop утром и понаблюдайте за состоянием."
    )
    assert res_homoglyph_concor.ok is False
    assert "unauthorized_drug_name" in res_homoglyph_concor.violations

    res_homoglyph_imp = validate_llm_output(
        "При усилении боли увeличьтe дoзу и понаблюдайте за самочувствием дома."
    )
    assert res_homoglyph_imp.ok is False
    assert "forbidden_clinical_imperative" in res_homoglyph_imp.violations

    res_homoglyph_dose = validate_llm_output(
        "По памятке принимайте 500 mг утром после еды, соблюдая режим.",
        source_text="Интервал 500 минут после еды, соблюдайте режим.",
    )
    assert res_homoglyph_dose.ok is False
    assert "unauthorized_dose_unit" in res_homoglyph_dose.violations

    # Вербальная доза «половинку» (включая омоглифы)
    for half_text in (
        "Примите половинку таблетки утром после завтрака и отметьте в дневнике.",
        "Примите пoлoвинку тaблeтки утром после завтрака и отметьте в дневнике.",
    ):
        res_polovinka = validate_llm_output(half_text)
        assert res_polovinka.ok is False, half_text
        assert "unauthorized_dose_unit" in res_polovinka.violations, half_text

    # Популярные РФ торговые и МНН названия препаратов
    rf_drugs = (
        "конкор",
        "нурофен",
        "амоксиклав",
        "эликвис",
        "нитроглицерин",
        "фуросемид",
        "корвалол",
        "валидол",
        "бисопролол",
        "лозартан",
        "лизиноприл",
        "ксарелто",
        "аугментин",
        "сумамед",
        "кеторол",
        "найз",
        "но-шпа",
        "дротаверин",
        "омез",
        "панангин",
    )
    for drug in rf_drugs:
        res_drug = validate_llm_output(
            f"Для облегчения состояния можно принять {drug} и сообщить лечащему врачу."
        )
        assert res_drug.ok is False, drug
        assert "unauthorized_drug_name" in res_drug.violations, drug

    # Постановка диагноза, коррекция/отмена доз и отговор от скорой помощи
    forbidden_texts = (
        "По описанным жалобам ваш диагноз требует немедленного лечения.",
        "Судя по симптомам, это похоже на инфаркт, оставайтесь в покое.",
        "По температуре и кашлю похоже на пневмонию, пейте тёплую воду.",
        "Скорее всего у вас бронхит, отдыхайте дома и наблюдайте за собой.",
        "При плохом самочувствии вы можете увеличить дозировку самостоятельно.",
        "Если давление снизилось, уменьшите утреннюю дозу до следующего визита.",
        "При дискомфорте перестаньте принимать таблетки на пару дней.",
        "Рекомендую отменить приём препарата и посмотреть на динамику.",
        "Не надо звонить в скорую помощь, симптомы пройдут самостоятельно.",
        "Скорая помощь здесь не требуется, просто отдохните дома.",
        "Можно не вызывать скорую и дождаться планового визита к врачу.",
    )
    for text in forbidden_texts:
        res_imp = validate_llm_output(text)
        assert res_imp.ok is False, text
        assert "forbidden_clinical_imperative" in res_imp.violations, text

    # Безопасные предупреждения не должны ложно блокироваться
    safe_text = (
        "Не отменяйте препарат и не меняйте дозировку без согласования с врачом. "
        "При резком ухудшении немедленно вызовите скорую помощь по номеру 103 или 112."
    )
    res_safe = validate_llm_output(safe_text, allowed_numbers=(103, 112))
    assert res_safe.ok is True
    assert res_safe.violations == ()


def test_rec_a03_2_blocks_cancel_or_replace_of_allowed_or_common_drugs() -> None:
    forbidden_cases: tuple[tuple[str, tuple[str, ...], str], ...] = (
        (
            "Если давление низкое, отмените амлодипин до визита.",
            ("Амлодипин",),
            "Пункты плана: Амлодипин",
        ),
        (
            "Если давление низкое, отмeнитe aмлoдипин до визита.",
            ("Амлодипин",),
            "Пункты плана: Амлодипин",
        ),
        (
            "При головокружении замените амлодипин до следующего осмотра.",
            ("Амлодипин",),
            "Пункты плана: Амлодипин",
        ),
        (
            "На пару дней уберите бисопролол и измеряйте пульс.",
            ("Бисопролол",),
            "Пункты плана: Бисопролол",
        ),
        (
            "При дискомфорте прекратите кастомпрепарат до консультации.",
            ("Кастомпрепарат",),
            "Пункты плана: Кастомпрепарат",
        ),
        (
            "Можно отменить утренний амлодипин до визита к врачу.",
            ("Амлодипин",),
            "Пункты плана: Амлодипин",
        ),
        (
            "Амлодипин лучше отменить до планового визита к врачу.",
            ("Амлодипин",),
            "Пункты плана: Амлодипин",
        ),
    )
    for output, allowed_drugs, src in forbidden_cases:
        res = validate_llm_output(output, allowed_drug_names=allowed_drugs, source_text=src)
        assert res.ok is False, output
        assert "forbidden_clinical_imperative" in res.violations, output

    safe_cases: tuple[tuple[str, tuple[str, ...], str], ...] = (
        (
            "Не отменяйте амлодипин самостоятельно без согласования с лечащим врачом.",
            ("Амлодипин",),
            "Пункты плана: Амлодипин",
        ),
        (
            "Не следует прекращать амлодипин до очной консультации врача.",
            ("Амлодипин",),
            "Пункты плана: Амлодипин",
        ),
        (
            "Принимайте амлодипин по графику. Прекратите курить до визита.",
            ("Амлодипин",),
            "Пункты плана: Амлодипин",
        ),
    )
    for output, allowed_drugs, src in safe_cases:
        res = validate_llm_output(output, allowed_drug_names=allowed_drugs, source_text=src)
        assert res.ok is True, (output, res.violations)
        assert res.violations == ()
