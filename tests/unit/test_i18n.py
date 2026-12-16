from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

import i18n.loader as loader_mod
from domain.escalation import EscalationReason
from i18n import (
    DEFAULT_CATALOG_PATH,
    REQUIRED_KEYS,
    REQUIRED_URGENT_KEYS,
    I18nCatalogError,
    I18nFormatError,
    I18nKeyError,
    load_catalog,
    pluralize_ru,
    t,
)


def _write_catalog(
    tmp_path: Path,
    overrides: dict[str, object] | None = None,
    drop: set[str] | None = None,
) -> Path:
    raw = yaml.safe_load(DEFAULT_CATALOG_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    data: dict[str, object] = dict(raw)
    if drop is not None:
        for key in drop:
            data.pop(key, None)
    if overrides is not None:
        data.update(overrides)
    target = tmp_path / "catalog.yaml"
    target.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return target


def test_default_catalog_has_all_131_required_keys() -> None:
    catalog = load_catalog()

    assert len(REQUIRED_KEYS) == 131
    assert REQUIRED_KEYS.issubset(catalog.keys())
    assert len(catalog.keys()) == 131
    assert REQUIRED_URGENT_KEYS.issubset(catalog.urgent_keys())
    assert catalog.has_key("urgent_default")
    assert not catalog.has_key("nonexistent_key")
    for removed_key in (
        "btn_visit_check",
        "reminder_quiet_hours_notice",
        "error_unreachable_notice",
    ):
        assert removed_key not in REQUIRED_KEYS
        assert not catalog.has_key(removed_key)


def test_urgent_keys_satisfy_clinical_safety_invariants() -> None:
    catalog = load_catalog()
    forbidden_phrases = (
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
    dose_unit_re = re.compile(r"\b\d+\s*(?:мг|мл|таблет|капсул)")

    assert catalog.urgent_keys() == REQUIRED_URGENT_KEYS
    for key in catalog.urgent_keys():
        rendered = catalog.render(key)
        normalized = rendered.lower().replace("ё", "е")
        assert "103" in rendered
        assert "112" in rendered
        assert "{" not in rendered
        assert "}" not in rendered
        for phrase in forbidden_phrases:
            assert phrase not in normalized
        assert dose_unit_re.search(normalized) is None


def test_disclaimers_telegram_warning_and_zero_digit_dose_refusal() -> None:
    catalog = load_catalog()

    for key in ("onboarding_disclaimer", "help_text"):
        text = catalog.get(key)
        assert "не является медицинским изделием" in text.lower()
        assert "103" in text
        assert "112" in text

    telegram_warning = catalog.get("onboarding_telegram_warning")
    assert "telegram" in telegram_warning.lower()

    dose_refusal = catalog.get("dose_refusal")
    assert "врач" in dose_refusal.lower()
    assert re.search(r"\d", dose_refusal) is None


@pytest.mark.parametrize("dropped_key", ["urgent_bleeding", "onboarding_disclaimer"])
def test_missing_required_keys_fail_closed(tmp_path: Path, dropped_key: str) -> None:
    path = _write_catalog(tmp_path, drop={dropped_key})

    with pytest.raises(I18nCatalogError) as exc_info:
        load_catalog(path)

    assert exc_info.value.code == "I18N_CATALOG_INVALID"


@pytest.mark.parametrize(
    "bad_urgent_text",
    [
        "Срочно вызовите скорую помощь по номеру 103.",
        "Вызовите 103 или 112. Врач уже в курсе ситуации.",
        "Вызовите 103 или 112. Подождите ответа в чате.",
        "Уважаемый {name}, срочно вызовите 103 или 112.",
        "Примите 500 мг препарата и вызовите 103 или 112.",
    ],
)
def test_urgent_safety_violations_fail_closed(
    tmp_path: Path,
    bad_urgent_text: str,
) -> None:
    path = _write_catalog(tmp_path, overrides={"urgent_default": bad_urgent_text})

    with pytest.raises(I18nCatalogError):
        load_catalog(path)


def test_custom_urgent_key_without_103_fails_closed(tmp_path: Path) -> None:
    path = _write_catalog(
        tmp_path,
        overrides={"urgent_custom": "Срочно позвоните 112 и обратитесь к врачу."},
    )

    with pytest.raises(I18nCatalogError):
        load_catalog(path)


def test_dose_refusal_disclaimer_and_telegram_warning_violations(tmp_path: Path) -> None:
    bad_dose_path = _write_catalog(
        tmp_path,
        overrides={"dose_refusal": "Коррекцию 500 определяет только лечащий врач."},
    )
    with pytest.raises(I18nCatalogError):
        load_catalog(bad_dose_path)

    bad_dose_no_doctor = _write_catalog(
        tmp_path,
        overrides={"dose_refusal": "Бот не даёт рекомендаций по препаратам."},
    )
    with pytest.raises(I18nCatalogError):
        load_catalog(bad_dose_no_doctor)

    bad_disclaimer_path = _write_catalog(
        tmp_path,
        overrides={"onboarding_disclaimer": "Помощник по лечению. Звоните 103 или 112."},
    )
    with pytest.raises(I18nCatalogError):
        load_catalog(bad_disclaimer_path)

    bad_help_path = _write_catalog(
        tmp_path,
        overrides={"help_text": "Справка. Звоните 103 или 112."},
    )
    with pytest.raises(I18nCatalogError):
        load_catalog(bad_help_path)

    bad_tg_path = _write_catalog(
        tmp_path,
        overrides={"onboarding_telegram_warning": "Переписка ведётся в обычном чате."},
    )
    with pytest.raises(I18nCatalogError):
        load_catalog(bad_tg_path)


def test_io_yaml_schema_and_empty_value_errors(tmp_path: Path) -> None:
    missing_path = tmp_path / "does_not_exist.yaml"
    with pytest.raises(I18nCatalogError):
        load_catalog(missing_path)

    bad_yaml_path = tmp_path / "broken.yaml"
    bad_yaml_path.write_text(":::[", encoding="utf-8")
    with pytest.raises(I18nCatalogError):
        load_catalog(bad_yaml_path)

    non_dict_path = tmp_path / "list.yaml"
    non_dict_path.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(I18nCatalogError):
        load_catalog(non_dict_path)

    empty_val_path = _write_catalog(tmp_path, overrides={"btn_taken": "   "})
    with pytest.raises(I18nCatalogError):
        load_catalog(empty_val_path)

    nested_val_path = _write_catalog(tmp_path, overrides={"btn_taken": {"nested": "x"}})
    with pytest.raises(I18nCatalogError):
        load_catalog(nested_val_path)


@pytest.mark.parametrize(
    "bad_template",
    [
        "Привет, {user.name}!",
        "Позиционный {0}",
        "Незакрытая скобка {",
        "Лишняя скобка }",
    ],
)
def test_malformed_placeholder_syntax_fails_closed(
    tmp_path: Path,
    bad_template: str,
) -> None:
    path = _write_catalog(tmp_path, overrides={"btn_taken": bad_template})

    with pytest.raises(I18nCatalogError):
        load_catalog(path)


def test_render_and_single_pass_substitution() -> None:
    catalog = load_catalog()

    snoozed = catalog.render("reminder_snoozed", minutes=15, next_time="09:15")
    assert "15 мин" in snoozed
    assert "09:15" in snoozed

    welcome = t("onboarding_welcome", display_name="{next_time}")
    assert "{next_time}" in welcome

    assert t("btn_taken") == "Принял(а)"


def test_unknown_key_and_format_param_errors() -> None:
    catalog = load_catalog()

    with pytest.raises(I18nKeyError) as key_exc:
        catalog.render("nonexistent_key")
    assert key_exc.value.code == "I18N_KEY_NOT_FOUND"

    with pytest.raises(I18nKeyError):
        catalog.get("nonexistent_key")

    with pytest.raises(I18nFormatError) as missing_exc:
        catalog.render("reminder_snoozed", minutes=15)
    assert missing_exc.value.code == "I18N_FORMAT_ERROR"

    with pytest.raises(I18nFormatError):
        catalog.render("btn_taken", extra=1)

    with pytest.raises(I18nFormatError):
        catalog.render("reminder_snoozed", minutes=True, next_time="09:15")


def test_duplicate_yaml_keys_fail_closed(tmp_path: Path) -> None:
    base_text = DEFAULT_CATALOG_PATH.read_text(encoding="utf-8")
    dup_path = tmp_path / "duplicate_keys.yaml"
    dup_path.write_text(f'{base_text}\nbtn_taken: "Дубликат"\n', encoding="utf-8")

    with pytest.raises(I18nCatalogError) as exc_info:
        load_catalog(dup_path)

    assert exc_info.value.code == "I18N_CATALOG_INVALID"


@pytest.mark.parametrize(
    "bad_urgent_text",
    [
        "Вызовите 103 или 112. Подождите  ответа в чате.",
        "Вызовите 103 или 112. Подождите" + "\n" + "ответа в чате.",
        "Вызовите 103 или 112. Подождите" + "\u00a0" + "ответа в чате.",
        "Вызовите 103 или 112. Ожида" + "и\u0306" + "те врача.",
        "Срочно позвоните 1034 или 112.",
        "Срочно позвоните 103 или 1125.",
        "Срочно позвоните 0103 или 112.",
        "Примите 100 мкг препарата и вызовите 103 или 112.",
        "Примите 2 таб. и вызовите 103 или 112.",
        "Примите 500 mg и вызовите 103 или 112.",
        "Примите 250 mcg и вызовите 103 или 112.",
        "Примите 10 ml и вызовите 103 или 112.",
        "Примите 10 капель и вызовите 103 или 112.",
        "Примите 5 кап. и вызовите 103 или 112.",
        "Примите 2 дозы и вызовите 103 или 112.",
        "Примите 1 г. и вызовите 103 или 112.",
        "Примите 10 ед. и вызовите 103 или 112.",
    ],
)
def test_urgent_bypasses_fail_closed(
    tmp_path: Path,
    bad_urgent_text: str,
) -> None:
    path = _write_catalog(tmp_path, overrides={"urgent_default": bad_urgent_text})

    with pytest.raises(I18nCatalogError):
        load_catalog(path)


@pytest.mark.parametrize("disclaimer_key", ["onboarding_disclaimer", "help_text"])
@pytest.mark.parametrize(
    "bad_text",
    [
        "Исследовательский прототип, не является медицинским изделием. Звоните 1034 или 112.",
        "Исследовательский прототип, не является медицинским изделием. Звоните 103 или 1125.",
    ],
)
def test_disclaimer_digit_boundaries_fail_closed(
    tmp_path: Path,
    disclaimer_key: str,
    bad_text: str,
) -> None:
    path = _write_catalog(tmp_path, overrides={disclaimer_key: bad_text})

    with pytest.raises(I18nCatalogError):
        load_catalog(path)


@pytest.mark.parametrize(
    "bad_dose_refusal",
    [
        "Коррекцию \u00bd дозы определяет только лечащий врач.",
        "Коррекцию \u2160 дозы определяет только лечащий врач.",
        "Коррекцию \u0662 дозы определяет только лечащий врач.",
    ],
)
def test_dose_refusal_rejects_unicode_numeric_characters(
    tmp_path: Path,
    bad_dose_refusal: str,
) -> None:
    path = _write_catalog(tmp_path, overrides={"dose_refusal": bad_dose_refusal})

    with pytest.raises(I18nCatalogError):
        load_catalog(path)


@pytest.mark.parametrize(
    "static_key",
    [
        "dose_refusal",
        "onboarding_disclaimer",
        "onboarding_telegram_warning",
        "help_text",
    ],
)
def test_static_safety_keys_forbid_placeholders(
    tmp_path: Path,
    static_key: str,
) -> None:
    base_catalog = load_catalog()
    mutated_value = f"{base_catalog.get(static_key)} {{injected}}"
    path = _write_catalog(tmp_path, overrides={static_key: mutated_value})

    with pytest.raises(I18nCatalogError):
        load_catalog(path)


@pytest.mark.parametrize("bad_float", [float("nan"), float("inf"), float("-inf")])
def test_render_rejects_non_finite_floats(bad_float: float) -> None:
    catalog = load_catalog()

    with pytest.raises(I18nFormatError) as exc_info:
        catalog.render("metrics_saved", title="Пульс", value=bad_float, unit="уд/мин")

    assert exc_info.value.code == "I18N_FORMAT_ERROR"


@pytest.mark.parametrize(
    "bad_urgent_text",
    [
        "Примите 2 капли препарата и вызовите 103 или 112.",
        "Примите 1 каплю препарата и вызовите 103 или 112.",
        "Введите 10 единиц инсулина и вызовите 103 или 112.",
        "Примите 2 грамма препарата и вызовите 103 или 112.",
        "Примите \u00bd таблетки и вызовите 103 или 112.",
        "Примите 500 МЕ препарата и вызовите 103 или 112.",
        "Примите 500 IU препарата и вызовите 103 или 112.",
        "Примите 1,5 таблетки и вызовите 103 или 112.",
        "Примите 0.5 мг препарата и вызовите 103 или 112.",
        "Срочно позвоните 103а или 112.",
        "Срочно позвоните 103 или 112б.",
        "Срочно позвоните 103\u200bа или 112.",
        "Вызовите 103 или 112. Подождите\u200b ответа в чате.",
        "Вызовите 103 или 112. Подождите\u00ad ответа в чате.",
    ],
)
def test_urgent_inflections_fractions_units_and_cf_fail_closed(
    tmp_path: Path,
    bad_urgent_text: str,
) -> None:
    path = _write_catalog(tmp_path, overrides={"urgent_default": bad_urgent_text})

    with pytest.raises(I18nCatalogError) as exc_info:
        load_catalog(path)

    assert exc_info.value.code == "I18N_CATALOG_INVALID"


@pytest.mark.parametrize(
    "valid_urgent_text",
    [
        "Немедленно вызовите скорую помощь по номеру 103/112.",
        "Немедленно вызовите скорую помощь (103) или (112).",
        "Немедленно вызовите скорую помощь 103. Или 112.",
    ],
)
def test_emergency_number_punctuation_boundaries_allowed(
    tmp_path: Path,
    valid_urgent_text: str,
) -> None:
    path = _write_catalog(tmp_path, overrides={"urgent_default": valid_urgent_text})

    catalog = load_catalog(path)

    assert catalog.get("urgent_default") == valid_urgent_text


@pytest.mark.parametrize(
    ("name", "yaml_suffix"),
    [
        ("single_char_interned_merge", '<<:\n  - a: "1"\n  - a: "2"\n'),
        ("anchored_alias_merge", '<<:\n  - &m\n    extra_key: "1"\n  - *m\n'),
        ("anchored_key_alias_merge", '<<:\n  - &k extra_key: "1"\n  - *k: "2"\n'),
    ],
)
def test_yaml_merge_blocks_fail_closed(
    tmp_path: Path,
    name: str,
    yaml_suffix: str,
) -> None:
    base_text = DEFAULT_CATALOG_PATH.read_text(encoding="utf-8")
    merge_path = tmp_path / f"{name}.yaml"
    merge_path.write_text(f"{base_text}\n{yaml_suffix}", encoding="utf-8")

    with pytest.raises(I18nCatalogError) as exc_info:
        load_catalog(merge_path)

    assert exc_info.value.code == "I18N_CATALOG_INVALID"


def test_yaml_recursion_error_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    path = _write_catalog(tmp_path)

    def raise_recursion(_raw_text: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(loader_mod, "_safe_load_unique", raise_recursion)

    with pytest.raises(I18nCatalogError) as exc_info:
        load_catalog(path)

    assert exc_info.value.code == "I18N_CATALOG_INVALID"


def test_human_copy_no_forbidden_jargon_and_new_keys_render() -> None:
    catalog = load_catalog()
    forbidden_terms = (
        "l3",
        "l4",
        "детерминирован",
        "шлюз деидентификации",
        "глобальный флаг",
        "триггер",
        "инициализац",
        "a-z, 0-9, _",
        "http 403",
        "red flag",
        "unreachable",
    )
    for key in sorted(catalog.keys()):
        normalized = catalog.get(key).lower().replace("ё", "е")
        for term in forbidden_terms:
            assert term not in normalized, f"Forbidden jargon {term!r} found in i18n key {key!r}"

    assert catalog.get("doctor_alert_urgent").startswith("СРОЧНОЕ УВЕДОМЛЕНИЕ: тревожные симптомы")
    assert catalog.get("doctor_alert_escalation").startswith("Требуется внимание врача")

    for cmd_key in ("onboarding_complete", "help_text"):
        txt = catalog.get(cmd_key)
        assert "/progress" in txt
        assert "/cancel" in txt

    # Separate consents remain distinct
    assert catalog.get("onboarding_consent_reminders") != catalog.get("onboarding_consent_doctor")
    assert catalog.get("btn_consent_reminders_off") != catalog.get("btn_consent_doctor_off")

    assert "Побочный эффект" in catalog.render("skip_reason_saved", reason_label="Побочный эффект")
    assert "22:30-07:30" in catalog.render("settings_quiet_updated", quiet_hours="22:30-07:30")
    assert "Москва" in catalog.render("settings_tz_updated", timezone="Москва (UTC+3)")
    assert "завершён" in catalog.get("plan_completed_notice")
    assert "опрос" in catalog.get("skip_reason_side_effect_followup").lower()
    assert catalog.get("btn_done") == "Выполнил(а)"
    assert catalog.get("reminder_marked_done") == "Отметка «Выполнил(а)» сохранена. Спасибо!"
    assert (
        catalog.render("reminder_repeat", attempt=2, due_time="10:00")
        == "Повторное напоминание (попытка 2): действие по плану в 10:00."
    )


@pytest.mark.parametrize(
    ("count", "expected_phrase"),
    [
        (0, "пропущенных отметок"),
        (1, "пропущенную отметку"),
        (2, "пропущенные отметки"),
        (3, "пропущенные отметки"),
        (4, "пропущенные отметки"),
        (5, "пропущенных отметок"),
        (11, "пропущенных отметок"),
        (12, "пропущенных отметок"),
        (13, "пропущенных отметок"),
        (14, "пропущенных отметок"),
        (21, "пропущенную отметку"),
        (22, "пропущенные отметки"),
        (25, "пропущенных отметок"),
    ],
)
def test_pluralize_ru_and_adherence_soft_nudge(count: int, expected_phrase: str) -> None:
    phrase = pluralize_ru(
        count,
        "пропущенную отметку",
        "пропущенные отметки",
        "пропущенных отметок",
    )
    assert phrase == expected_phrase
    rendered = t("adherence_soft_nudge", missed_count=count, missed_phrase=phrase)
    assert f"{count} {expected_phrase} подряд" in rendered


def test_doctor_alert_reason_and_consultation_keys_are_russian_and_required() -> None:
    cyrillic_re = re.compile(r"[А-Яа-яЁё]")
    consultation_sources = ("triage", "button", "faq_fallback", "dose_question")

    for reason in EscalationReason:
        key = f"alert_reason_{reason.value}"
        assert key in REQUIRED_KEYS
        label = t(key)
        assert label.strip() != ""
        assert cyrillic_re.search(label), f"Expected Cyrillic text for {key}: {label!r}"
        assert reason.value not in label.lower()

    for source in consultation_sources:
        key = f"alert_consultation_{source}"
        assert key in REQUIRED_KEYS
        label = t(key)
        assert label.strip() != ""
        assert cyrillic_re.search(label), f"Expected Cyrillic text for {key}: {label!r}"
        assert source not in label.lower()
        assert "consultation:" not in label.lower()
