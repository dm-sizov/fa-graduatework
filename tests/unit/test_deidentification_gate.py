from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import pytest

from application.llm.deidentification import (
    DeidentificationGate,
    GateBlockedError,
    _assert_no_residual_pii,
    build_relative_day_context,
    render_deterministic_summary,
    render_relative_day_context,
)
from infrastructure.logging import REDACTED_VALUE, scrub_sensitive_fields
from infrastructure.protocol_files import load_protocol_file

REPO_ROOT = Path(__file__).resolve().parents[2]

# (case_id, raw_text, known_names, forbidden_substrings, expected_tag_prefixes)
SYNTHETIC_PII_CORPUS: tuple[
    tuple[str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...]],
    ...,
] = (
    (
        "full_fio_male",
        "Пациент Козлов Артём Андреевич отметил улучшение самочувствия.",
        (),
        ("Козлов", "Артём", "Андреевич"),
        ("[PERSON_",),
    ),
    (
        "full_fio_female",
        "Обратилась Беляева Наталья Игоревна, температура 36.7.",
        (),
        ("Беляева", "Наталья", "Игоревна"),
        ("[PERSON_",),
    ),
    (
        "hyphenated_surname_fio",
        "Наблюдается Фролов-Романов Сергей Павлович по плану контроля.",
        (),
        ("Фролов-Романов", "Сергей", "Павлович"),
        ("[PERSON_",),
    ),
    (
        "surname_initials",
        "Консультацию запросил Громов А.С. сегодня утром.",
        (),
        ("Громов", "А.С."),
        ("[PERSON_",),
    ),
    (
        "initials_surname",
        "Ответ подготовлен для М.В. Ковалёва по результатам опроса.",
        (),
        ("Ковалёва", "М.В."),
        ("[PERSON_",),
    ),
    (
        "name_patronymic_two_words",
        "Прошу передать вопрос Олегу Владимировичу до вечернего приёма.",
        (),
        ("Олегу", "Владировичу"),
        ("[PERSON_",),
    ),
    (
        "surname_name_two_words",
        "Записана Захарова Оксана для повторного контроля.",
        (),
        ("Захарова", "Оксана"),
        ("[PERSON_",),
    ),
    (
        "known_name_inflected_male",
        "Передайте Денису, что давление 120/80 соответствует норме, и позвоните Дениса.",
        ("Денис",),
        ("Денису", "Дениса"),
        ("[PERSON_",),
    ),
    (
        "known_name_inflected_female",
        "Пульс 70 для Оксаны Захаровой, сообщите Оксане Захаровой про график.",
        ("Оксана Захарова",),
        ("Оксаны", "Захаровой", "Оксане"),
        ("[PERSON_",),
    ),
    (
        "known_name_exact_and_declined",
        "Для Валерия Тимофеева план продлён; Валерий отметил все напоминания.",
        ("Валерий Тимофеев",),
        ("Валерия", "Тимофеева", "Валерий"),
        ("[PERSON_",),
    ),
    (
        "phone_plus7_formatted",
        "Мой контактный номер +7 (999) 123-45-67 для связи.",
        (),
        ("999", "123-45-67"),
        ("[PHONE_",),
    ),
    (
        "phone_8_hyphenated",
        "Можно перезвонить на 8-916-555-01-02 после обеда.",
        (),
        ("916", "555-01-02"),
        ("[PHONE_",),
    ),
    (
        "phone_plus7_compact",
        "Новый номер телефона: +79031112233.",
        (),
        ("79031112233", "9031112233"),
        ("[PHONE_",),
    ),
    (
        "phone_8_parens",
        "Городской телефон 8(495)1234567 доступен вечером.",
        (),
        ("495", "1234567"),
        ("[PHONE_",),
    ),
    (
        "email_standard",
        "Выписку удобно получить на artem.kozlov@example.test.",
        (),
        ("artem.kozlov@example.test", "example.test"),
        ("[EMAIL_",),
    ),
    (
        "email_clinic",
        "Почта для уведомлений: patient_42@clinic.ru.",
        (),
        ("patient_42@clinic.ru", "clinic.ru"),
        ("[EMAIL_",),
    ),
    (
        "date_dd_mm_yyyy_dot",
        "Дата рождения: 12.03.1985, указана при приёме.",
        (),
        ("12.03.1985", "1985"),
        ("[DATE_",),
    ),
    (
        "date_iso",
        "Выписка оформлена 1985-03-12 после осмотра.",
        (),
        ("1985-03-12",),
        ("[DATE_",),
    ),
    (
        "date_slash",
        "Повторное обращение назначено на 05/11/1990.",
        (),
        ("05/11/1990",),
        ("[DATE_",),
    ),
    (
        "date_russian_month_year_abbr",
        "Операция проведена 12 марта 1985 г. без осложнений.",
        (),
        ("12 марта 1985",),
        ("[DATE_",),
    ),
    (
        "date_russian_month_year_plain",
        "Дата рождения 3 января 1978, жалоб нет.",
        (),
        ("3 января 1978",),
        ("[DATE_",),
    ),
    (
        "address_moscow_full",
        "Адрес проживания: 123456, г. Москва, ул. Ленина, д. 10, кв. 25.",
        (),
        ("123456", "Москва", "Ленина"),
        ("[ADDRESS_",),
    ),
    (
        "address_kazan_corpus",
        "Доставка документов: г. Казань, пр-т Победы, д. 42А, корп. 2, кв. 7.",
        (),
        ("Казань", "Победы"),
        ("[ADDRESS_",),
    ),
    (
        "address_street_only",
        "Нахожусь по адресу ул. Тверская, д. 5.",
        (),
        ("Тверская",),
        ("[ADDRESS_",),
    ),
    (
        "address_city_cue_spb",
        "Сейчас проживаю в Санкт-Петербурге, чувствую себя стабильно.",
        (),
        ("Санкт-Петербурге",),
        ("[ADDRESS_",),
    ),
    (
        "doc_passport_spaced",
        "Данные документа: паспорт 4510 123456 подтверждён.",
        (),
        ("4510", "123456"),
        ("[DOC_",),
    ),
    (
        "doc_passport_series_number",
        "Документ серия 4012 номер 654321 проверен.",
        (),
        ("4012", "654321"),
        ("[DOC_",),
    ),
    (
        "doc_snils",
        "Номер СНИЛС 123-456-789 01 прикреплён к карте.",
        (),
        ("123-456-789 01", "456-789"),
        ("[DOC_",),
    ),
    (
        "doc_oms_spaced",
        "Полис ОМС 1234 5678 9012 3456 действующий.",
        (),
        ("1234 5678 9012 3456", "9012"),
        ("[DOC_",),
    ),
    (
        "doc_oms_compact",
        "Указан полис 1234567890123456 при регистрации.",
        (),
        ("1234567890123456",),
        ("[DOC_",),
    ),
    (
        "telegram_at_handle",
        "Пишите в мессенджер @frolov_patient при необходимости.",
        (),
        ("@frolov_patient", "frolov_patient"),
        ("[HANDLE_",),
    ),
    (
        "telegram_https_link",
        "Ссылка на профиль: https://t.me/patient_test для связи.",
        (),
        ("t.me/patient_test", "patient_test"),
        ("[HANDLE_",),
    ),
    (
        "telegram_tg_resolve",
        "Канал связи tg://resolve?domain=doc_helper активен.",
        (),
        ("doc_helper", "tg://resolve"),
        ("[HANDLE_",),
    ),
    (
        "multi_entity_consultation_1",
        (
            "Здравствуйте! Я Егорова Марина Викторовна, 14.07.1988, "
            "тел. +7 (915) 222-33-44, почта marina.egorova@example.test. "
            "Температура 36.8, боль 3/10, давление 120/80."
        ),
        ("Егорова Марина Викторовна",),
        (
            "Егорова",
            "Марина",
            "Викторовна",
            "14.07.1988",
            "222-33-44",
            "marina.egorova@example.test",
        ),
        ("[PERSON_", "[DATE_", "[PHONE_", "[EMAIL_"),
    ),
    (
        "multi_entity_consultation_2",
        (
            "Меня зовут Тимофеев Виктор, живу по адресу г. Москва, ул. Арбат, д. 12, кв. 4. "
            "СНИЛС 321-654-987 00, профиль @timofeev_v. Пульс 74, принял 500 мг."
        ),
        ("Тимофеев Виктор",),
        ("Тимофеев", "Виктор", "Москва", "Арбат", "321-654-987 00", "@timofeev_v"),
        ("[PERSON_", "[ADDRESS_", "[DOC_", "[HANDLE_"),
    ),
    (
        "address_hyphenated_spb",
        "Нахожусь в г. Санкт-Петербург на лечении.",
        (),
        ("Санкт-Петербург",),
        ("[ADDRESS_",),
    ),
    (
        "address_hyphenated_rostov",
        "Приехал из г. Ростов-на-Дону вчера.",
        (),
        ("Ростов-на-Дону",),
        ("[ADDRESS_",),
    ),
    (
        "address_full_word_gorod_spb",
        "Проживаю в город Санкт-Петербург постоянно.",
        (),
        ("Санкт-Петербург",),
        ("[ADDRESS_",),
    ),
    (
        "address_prosp_and_inflected_streets",
        "Точки: просп. Мира, на улице Пушкина, у проспекта Вернадского, в переулке Арбатском.",
        (),
        ("Мира", "Пушкина", "Вернадского", "Арбатском"),
        ("[ADDRESS_",),
    ),
    (
        "address_bulvar_shosse_nab_ploshchad",
        (
            "Маршрут: на бульваре Цветном, по шоссе Энтузиастов, "
            "на набережной Фонтанки, на площади Гагарина."
        ),
        (),
        ("Цветном", "Энтузиастов", "Фонтанки", "Гагарина"),
        ("[ADDRESS_",),
    ),
    (
        "address_post_positioned_streets",
        "Адреса: Ленинский проспект, д. 15 и Невский пр., д. 4.",
        (),
        ("Ленинский", "Невский"),
        ("[ADDRESS_",),
    ),
    (
        "address_case_insensitive_prefix_and_city",
        "Записано: Ул. Ленина, д. 8 и г. москва.",
        (),
        ("Ленина", "москва"),
        ("[ADDRESS_",),
    ),
    (
        "address_live_in_tyumen",
        "Я живу в Тюмени и регулярно измеряю давление.",
        (),
        ("Тюмени",),
        ("[ADDRESS_",),
    ),
    (
        "person_hyphenated_multi_cap",
        "При обращении Денис Козлов-Громов сообщил про стабильный пульс.",
        (),
        ("Денис", "Козлов-Громов"),
        ("[PERSON_",),
    ),
    (
        "person_hyphenated_intro",
        "Меня зовут Козлов-Громов, давление 120/80.",
        (),
        ("Козлов-Громов",),
        ("[PERSON_",),
    ),
    (
        "person_all_caps_fio",
        "ПАЦИЕНТ КОЗЛОВ АРТЁМ АНДРЕЕВИЧ ПРОШЁЛ ПЛАНОВЫЙ ПРИЁМ.",
        (),
        ("КОЗЛОВ", "АРТЁМ", "АНДРЕЕВИЧ"),
        ("[PERSON_",),
    ),
    (
        "person_all_lowercase_fio",
        "козлов денис андреевич отметил стабильное самочувствие.",
        (),
        ("козлов", "денис", "андреевич"),
        ("[PERSON_",),
    ),
    (
        "person_role_word_not_consumed_as_surname",
        "Пациентка Ольга Сергеевна Ким и Больная Анна Петровна Ли чувствуют себя хорошо.",
        (),
        ("Ольга", "Сергеевна", "Ким", "Анна", "Петровна", "Ли"),
        ("[PERSON_",),
    ),
    (
        "phone_unicode_dashes_and_dots",
        "Телефоны: +7 (916) 123\u201345\u201367, 8.999.123.45.67 и 8 (999) 123.45.67.",
        (),
        ("916", "123\u201345\u201367", "999", "123.45.67"),
        ("[PHONE_",),
    ),
    (
        "doc_snils_unicode_dashes",
        "СНИЛС 123\u2013456\u2013789 01 прикреплён к карте.",
        (),
        ("123\u2013456\u2013789 01",),
        ("[DOC_",),
    ),
    (
        "doc_passport_with_comma",
        "Паспорт серия 4509, № 123456 подтверждён.",
        (),
        ("4509", "123456"),
        ("[DOC_",),
    ),
    (
        "date_yyyy_dot_and_slash",
        "Даты: 2026.02.01, 1985.03.15 и 2026/02/01 указаны в выписке.",
        (),
        ("2026.02.01", "1985.03.15", "2026/02/01"),
        ("[DATE_",),
    ),
    (
        "date_short_birth_year_cues",
        "Пациент родился 12.03.85, в анкете д.р. 12.03.85.",
        (),
        ("12.03.85",),
        ("[DATE_",),
    ),
    (
        "telegram_private_invite",
        "Приватная ссылка t.me/+AbCdEfGhIjK для связи.",
        (),
        ("AbCdEfGhIjK", "t.me/+"),
        ("[HANDLE_",),
    ),
    (
        "known_names_short_vowel_and_fleeting_stems",
        "Сообщите Оле, Ане, Яне, Павлу, Павла, Льву, Льва, Петру и Петра про график.",
        ("Оля", "Аня", "Яна", "Павел", "Лев", "Пётр"),
        ("Оле", "Ане", "Яне", "Павлу", "Павла", "Льву", "Льва", "Петру", "Петра"),
        ("[PERSON_",),
    ),
    (
        "person_all_lowercase_fio_variants",
        (
            "Приём: денис андреевич козлов, захарова оксана дмитриевна "
            "и пациентка ольга сергеевна ким."
        ),
        (),
        ("денис", "андреевич", "козлов", "захарова", "оксана", "дмитриевна", "ольга", "ким"),
        ("[PERSON_",),
    ),
    (
        "address_postal_code_no_comma_and_pr_street",
        "Отправить по адресу 123456 г. Москва и на пр. Мира, д. 5.",
        (),
        ("123456", "Москва", "Мира"),
        ("[ADDRESS_",),
    ),
    (
        "date_post_birth_short_and_year",
        "Пациент 12.03.85 г.р. и пациентка 1985 г.р. на контроле.",
        (),
        ("12.03.85", "1985"),
        ("[DATE_",),
    ),
    (
        "date_born_in_year_male_female",
        "Пациент родился в 1985 году, пациентка родилась в 1985 году.",
        (),
        ("1985",),
        ("[DATE_",),
    ),
    (
        "date_birth_space_separated",
        "В карте указано д.р. 12 03 1985, жалоб нет.",
        (),
        ("12 03 1985", "1985"),
        ("[DATE_",),
    ),
    (
        "address_house_corpus_apartment_full",
        "Адрес: дом 15, корпус 2, квартира 42.",
        (),
        ("дом 15", "корпус 2", "квартира 42"),
        ("[ADDRESS_",),
    ),
    (
        "address_house_korp_kv_short",
        "Проживание: д. 15 корп. 2 кв. 42, самочувствие стабильное.",
        (),
        ("д. 15", "корп. 2", "кв. 42"),
        ("[ADDRESS_",),
    ),
    (
        "known_names_adjectival_surnames",
        "Передайте карту для Горького, Белого, Белой и свяжитесь с Донским.",
        ("Горький", "Белый", "Донской"),
        ("Горького", "Белого", "Белой", "Донским"),
        ("[PERSON_",),
    ),
)


def test_pii_corpus_has_at_least_25_samples_and_zero_miss_rate() -> None:
    assert len(SYNTHETIC_PII_CORPUS) >= 25
    gate = DeidentificationGate()
    missed: list[tuple[str, str]] = []
    for case_id, raw_text, known_names, forbidden, _ in SYNTHETIC_PII_CORPUS:
        payload = gate.sanitize(raw_text, known_names=known_names)
        lowered = payload.sanitized_text.lower()
        for fragment in forbidden:
            if fragment.lower() in lowered:
                missed.append((case_id, fragment))
    assert missed == []


@pytest.mark.parametrize(
    ("case_id", "raw_text", "known_names", "forbidden", "expected_prefixes"),
    SYNTHETIC_PII_CORPUS,
    ids=[row[0] for row in SYNTHETIC_PII_CORPUS],
)
def test_gate_redacts_synthetic_pii_with_expected_tags(
    case_id: str,
    raw_text: str,
    known_names: tuple[str, ...],
    forbidden: tuple[str, ...],
    expected_prefixes: tuple[str, ...],
) -> None:
    del case_id
    gate = DeidentificationGate()
    payload = gate.sanitize(raw_text, known_names=known_names)

    assert payload.replacement_count >= len(expected_prefixes)
    lowered = payload.sanitized_text.lower()
    for fragment in forbidden:
        assert fragment.lower() not in lowered
    for prefix in expected_prefixes:
        assert prefix in payload.sanitized_text


@pytest.mark.parametrize(
    "clinical_text",
    [
        "Температура 36.6, давление 120/80, пульс 72, боль 4/10.",
        "День 3 плана: принял Ибупрофен 500 мг после еды без побочных эффектов.",
        "Парацетамол и Амоксициллин по расписанию: выполнено 8, пропущено 1.",
        "Уровень триажа routine, давление 135/85 мм рт. ст., температура 37.1.",
        "День 14 плана: все вечерние напоминания выполнены вовремя.",
        "Пункты плана: Амлодипин 5 мг." + "\n" + "Приверженность: выполнено 8, пропущено 1.",
        "Обычная дозировка составляет 500 мг. При появлении сыпи обратитесь к врачу.",
        "Принимать 100 мкг. Утром натощак.",
        "Результат хорош. Завтра повторный приём.",
        "АД 120-80 130-85 за сегодня.",
        "Пульс за 4 дня: 72 74 76 78 уд/мин.",
        "Манжета на уровне сердца при измерении давления.",
        "При усилении головной боли измерьте давление и обратитесь к врачу.",
        "Принимайте препарат по основной схеме лечащего врача.",
        "Самочувствие после дневной прогулки стабильное.",
        "Режим для повседневной активности соблюдается полностью.",
        "Дневник для ежедневной оценки самочувствия и пульса.",
        "Рекомендации по клиничной картине согласованы на приёме.",
        "Принимать 1 г. Утром после завтрака.",
        "Магний 2 г. Контроль через неделю.",
        "Пауза 30 с. Повторите измерение давления.",
        "Головная боль, тошнота и пр. симптомы.",
        "Показатели 140/90 свидетельствуют о повышении давления.",
        "Серия измерений 130/85 за утро.",
    ],
)
def test_clean_clinical_texts_pass_without_false_blocks_or_number_changes(
    clinical_text: str,
) -> None:
    gate = DeidentificationGate()
    payload = gate.sanitize(clinical_text)

    assert payload.replacement_count == 0
    assert payload.placeholder_map == {}
    assert payload.sanitized_text == clinical_text


@pytest.mark.parametrize(
    ("raw_text", "expected_reason", "secret_fragment"),
    [
        ("Карта пациента 123456789 без пометок.", "residual_digit_run", "123456789"),
        ("Идентификатор 9876543 сохранён.", "residual_digit_run", "9876543"),
        ("Странная запись @! в сообщении.", "residual_at_sign", "@!"),
        ("Неполная почта user@local в тексте.", "residual_at_sign", "user@local"),
        ("Указан мой паспорт XX999 без даты.", "residual_doc_marker", "XX999"),
        ("Постоянная прописка Уточняется сейчас.", "residual_doc_marker", "Уточняется"),
        ("Пациент написал: меня зовут неизвестно.", "residual_identity_marker", "неизвестно"),
        ("Указано: проживаю домтри рядом возле школы.", "residual_identity_marker", "домтри"),
        ("451012 мой паспорт указан в анкете.", "residual_doc_marker", "451012"),
        ("Серия 4509 без номера документа.", "residual_doc_marker", "4509"),
        ("Мой паспорт [DOC_1] в анкете.", "residual_doc_marker", "[DOC_1]"),
        ("Мой паспорт [DOC_1] XX999 указан.", "residual_doc_marker", "XX999"),
        ("СНИЛС 123-456-789 01. Мой паспорт [DOC_1] XX999.", "residual_doc_marker", "XX999"),
        ("Меня зовут [PERSON_1] в чате.", "residual_identity_marker", "[PERSON_1]"),
        ("Меня зовут [PERSON_1] Романов.", "residual_identity_marker", "Романов"),
        ("Пациент 85 г.р. на наблюдении.", "residual_identity_marker", "85"),
        ("Пациент 85 года рождения.", "residual_identity_marker", "85"),
        ("Пациентка родилась 12/85.", "residual_identity_marker", "12/85"),
        ("В анкете д.р. 12/85.", "residual_identity_marker", "12/85"),
        ("Адрес: неизвестно.", "residual_identity_marker", "неизвестно"),
    ],
)
def test_gate_blocks_suspicious_residual_pii_without_leaking_values(
    raw_text: str,
    expected_reason: str,
    secret_fragment: str,
) -> None:
    gate = DeidentificationGate()
    with pytest.raises(GateBlockedError) as exc_info:
        gate.sanitize(raw_text)

    exc = exc_info.value
    assert exc.code == "DEIDENTIFICATION_GATE_BLOCKED"
    assert exc.details["reason"] == expected_reason
    assert secret_fragment not in str(exc)
    assert secret_fragment not in repr(exc.details)


def test_reassemble_round_trip_is_in_memory_readonly_and_collision_safe() -> None:
    gate = DeidentificationGate()
    original = (
        "Пациент Козлов Денис Андреевич (тел. +7 (912) 483-27-19, почта denis.kozlov@example.test) "
        "подтвердил, что Козлов Денис Андреевич просит связаться по +7 (912) 483-27-19."
    )
    payload = gate.sanitize(original, known_names=("Козлов Денис Андреевич",))

    assert isinstance(payload.placeholder_map, MappingProxyType)
    assert payload.sanitized_text.count("[PERSON_1]") == 2
    assert payload.sanitized_text.count("[PHONE_1]") == 2
    assert "[EMAIL_1]" in payload.sanitized_text
    assert gate.reassemble(payload.sanitized_text, payload.placeholder_map) == original

    # Single-pass substitution must not re-expand replacement values that look like placeholders.
    safe_map = MappingProxyType({"[PERSON_1]": "[PHONE_1]", "[PHONE_1]": "ACTUAL"})
    assert gate.reassemble("A=[PERSON_1], B=[PHONE_1]", safe_map) == "A=[PHONE_1], B=ACTUAL"


def test_relative_day_context_contains_relative_offsets_and_zero_pii_or_dates() -> None:
    plan_start = datetime(2026, 5, 1, 8, 0, tzinfo=UTC)
    now = plan_start + timedelta(days=4, hours=3)
    ctx = build_relative_day_context(
        now=now,
        plan_started_at=plan_start,
        period_days=30,
        plan_item_titles=("Амлодипин", "Измерение АД"),
        taken=9,
        skipped=1,
        missed=0,
        adherence_rate=0.9,
        open_escalations=1,
        open_consultations=1,
        metrics=[
            (plan_start + timedelta(days=2), "systolic_bp", 128.0, "мм рт. ст."),
            (plan_start + timedelta(days=4), "temperature", 36.6, "C"),
        ],
        triage_events=[
            (plan_start + timedelta(days=3), "checkin", "contact_doctor", "elevated_bp"),
        ],
        recent_checkins_count=4,
    )
    rendered = render_relative_day_context(ctx)

    assert ctx.plan_day == 5
    assert "День 5 плана" in rendered
    assert "День 3 плана: систолическое АД 128 мм рт. ст." in rendered
    assert "День 5 плана: температура тела 36.6 °C" in rendered
    assert (
        "События оценки состояния: День 4 плана: уровень «нужна связь с врачом» "
        "(опрос самочувствия, повышенное давление)." in rendered
    )
    for raw_code in ("systolic_bp", "temperature", "contact_doctor", "checkin", "elevated_bp"):
        assert raw_code not in rendered
    assert "триажа" not in rendered.lower()
    assert "доля выполнения: 90%" in rendered
    assert "2026-" not in rendered
    assert ".2026" not in rendered
    assert "display_name" not in rendered
    assert "telegram_user_id" not in rendered

    gate = DeidentificationGate()
    payload = gate.sanitize(rendered)
    assert payload.replacement_count == 0
    assert payload.sanitized_text == rendered

    deterministic = render_deterministic_summary(ctx)
    assert "шаблон, без ИИ" in deterministic
    assert rendered in deterministic


def test_role_words_preserved_and_residual_tokens_after_generated_tags_blocked() -> None:
    gate = DeidentificationGate()
    payload = gate.sanitize("Пациентка Ольга Сергеевна Ким отметила улучшение.")
    assert payload.sanitized_text == "Пациентка [PERSON_1] отметила улучшение."
    assert "Ким" not in payload.sanitized_text

    with pytest.raises(GateBlockedError) as person_exc:
        _assert_no_residual_pii(
            "Меня зовут [PERSON_1] Романов.",
            known_names=(),
            generated_tags=frozenset({"[PERSON_1]"}),
        )
    assert person_exc.value.details["reason"] == "residual_identity_marker"

    with pytest.raises(GateBlockedError) as doc_exc:
        _assert_no_residual_pii(
            "Мой паспорт [DOC_1] XX999.",
            known_names=(),
            generated_tags=frozenset({"[DOC_1]"}),
        )
    assert doc_exc.value.details["reason"] == "residual_doc_marker"


def test_all_shipped_protocol_texts_pass_gate_with_zero_replacements_and_blocks() -> None:
    protocol_paths = sorted((REPO_ROOT / "protocols").glob("*.yaml"))
    assert len(protocol_paths) == 3

    gate = DeidentificationGate()
    for path in protocol_paths:
        spec = load_protocol_file(path)
        texts = [
            *(("faq", item.key, item.answer) for item in spec.faq),
            *(("card", card.key, card.body) for card in spec.educational_cards),
            *(("plan_item", str(idx), item.title) for idx, item in enumerate(spec.plan_items)),
        ]
        assert texts
        for kind, key, text in texts:
            payload = gate.sanitize(text)
            assert payload.replacement_count == 0, (
                f"{path.name} {kind}:{key} -> {payload.placeholder_map}"
            )
            assert payload.sanitized_text == text


def test_sentence_ending_birth_year_vitamin_c_and_five_digit_series() -> None:
    gate = DeidentificationGate()
    p1 = gate.sanitize("Пациент родился в 1985 г. Жалоб нет.")
    assert "1985" not in p1.sanitized_text
    assert p1.sanitized_text.endswith("г. Жалоб нет.")

    p2 = gate.sanitize("Дата рождения 12 марта 1985 г. Жалоб нет.")
    assert "1985" not in p2.sanitized_text
    assert p2.sanitized_text.endswith("г. Жалоб нет.")

    vit = "Принимаю витамин С. Самочувствие хорошее."
    assert gate.sanitize(vit).sanitized_text == vit

    with pytest.raises(GateBlockedError) as exc_info:
        gate.sanitize("Серия 450912 указана в карте.")
    assert exc_info.value.details["reason"] == "residual_doc_marker"


@pytest.mark.parametrize(
    ("raw_text", "leaked_tokens"),
    [
        (
            "Назначил Д.А. Козлов, передано Громову А.В.",
            ("Д.А.", "Козлов", "Громову", "А.В."),
        ),
        (
            "Сегодня М.В. Ковалёва звонила в клинику.",
            ("М.В.", "Ковалёва"),
        ),
        (
            "Передайте С.П. Фролову результаты.",
            ("С.П.", "Фролову"),
        ),
    ],
)
def test_initials_before_surname_after_capitalized_word_not_leaked(
    raw_text: str,
    leaked_tokens: tuple[str, ...],
) -> None:
    gate = DeidentificationGate()
    payload = gate.sanitize(raw_text)
    lowered = payload.sanitized_text.lower()
    for token in leaked_tokens:
        assert token.lower() not in lowered


def test_gate_redacts_dotless_addresses_city_abbrevs_short_names_and_log_urls() -> None:

    gate = DeidentificationGate()
    raw = "Проживаю в СПб, д 12 кв 34, индекс 190000, др 12.05.1980."
    payload = gate.sanitize(raw, known_names=("Ли",))
    for secret in ("СПб", "д 12", "кв 34", "190000", "12.05.1980"):
        assert secret not in payload.sanitized_text

    with pytest.raises(GateBlockedError) as phone_exc:
        gate.sanitize("Звоните на тел 123 45 67.")
    assert phone_exc.value.details["reason"] == "residual_digit_run"

    short_name_payload = gate.sanitize(
        "Пациент Ли сообщил о хорошем самочувствии.", known_names=("Ли",)
    )
    assert "[PERSON_" in short_name_payload.sanitized_text
    assert " Ли " not in short_name_payload.sanitized_text

    scrubbed = scrub_sensitive_fields(
        None,
        "info",
        {
            "event": "db_connect",
            "url": "postgresql+asyncpg://adherence:SuperSecret99@postgres:5432/adherence",
            "broker": "redis://:RedisPass42@redis:6379/0",
        },
    )
    assert "SuperSecret99" not in str(scrubbed["url"])
    assert REDACTED_VALUE in str(scrubbed["url"])
    assert "RedisPass42" not in str(scrubbed["broker"])
    assert REDACTED_VALUE in str(scrubbed["broker"])


def test_def003_newline_after_markers_redacts_or_blocks_fail_closed() -> None:
    gate = DeidentificationGate()

    p_name = gate.sanitize("Меня зовут\nАнна.")
    assert "Анна" not in p_name.sanitized_text
    assert "[PERSON_" in p_name.sanitized_text

    p_name_colon = gate.sanitize("Меня зовут:\nАнна.")
    assert "Анна" not in p_name_colon.sanitized_text
    assert "[PERSON_" in p_name_colon.sanitized_text

    p_bday = gate.sanitize("Дата рождения:\n12.03.1985.")
    assert "12.03.1985" not in p_bday.sanitized_text
    assert "[DATE_" in p_bday.sanitized_text

    p_addr = gate.sanitize("Адрес:\nМосква, ул Ленина 10.")
    for secret in ("Москва", "Ленина", "10"):
        assert secret not in p_addr.sanitized_text
    assert "[ADDRESS_" in p_addr.sanitized_text

    for raw_text, expected_reason in (
        ("Мой паспорт:\nАВ 123456", "residual_doc_marker"),
        ("Дата рождения:\n12/85.", "residual_identity_marker"),
        ("Меня зовут\nнеизвестно.", "residual_identity_marker"),
        ("Серия:\n4509 без номера документа.", "residual_doc_marker"),
        ("Адрес:\nнеизвестно.", "residual_identity_marker"),
    ):
        with pytest.raises(GateBlockedError) as exc_info:
            gate.sanitize(raw_text)
        assert exc_info.value.details["reason"] == expected_reason, raw_text


def test_def014_extended_pii_patterns_and_uppercase_cyrillic_guard() -> None:
    gate = DeidentificationGate()

    redacted_cases: tuple[tuple[str, tuple[str, ...], str], ...] = (
        ("Лежу в палате № 12, температура 36.8.", ("палате № 12", "12"), "[DOC_"),
        ("Медкарта 45678 обновлена врачом.", ("45678",), "[DOC_"),
        ("Карта № 1234 подтверждена.", ("1234",), "[DOC_"),
        ("История болезни № 54321 закрыта.", ("54321",), "[DOC_"),
        ("Отделение № 3 работает по графику.", ("Отделение № 3",), "[DOC_"),
        ("Прикреплён к поликлинике № 15.", ("поликлинике № 15", "15"), "[DOC_"),
        ("Указан год рождения: 1985 в анкете.", ("1985",), "[DATE_"),
        ("Пациент 1985 год рождения на контроле.", ("1985",), "[DATE_"),
        ("В анкете д/р 12.03.1985 без замечаний.", ("12.03.1985",), "[DATE_"),
        ("Городской телефон (495) 123-4567 доступен днём.", ("495", "123-4567"), "[PHONE_"),
        (
            "Адрес: г Москва, ул Ленина 10, кв 25.",
            ("Москва", "Ленина", "10", "25"),
            "[ADDRESS_",
        ),
        ("Проживаю на ул Ленина 10 без изменений.", ("Ленина", "10"), "[ADDRESS_"),
        ("Канал https://t.me/s/patient_channel/42 активен.", ("patient_channel",), "[HANDLE_"),
        ("Пишите на telegram.dog/patient_user при вопросах.", ("patient_user",), "[HANDLE_"),
    )
    for raw_text, forbidden, expected_prefix in redacted_cases:
        payload = gate.sanitize(raw_text)
        assert expected_prefix in payload.sanitized_text, raw_text
        for secret in forbidden:
            assert secret not in payload.sanitized_text, (raw_text, secret)

    for blocked_text, expected_reason in (
        ("Мой паспорт АВ без цифр.", "residual_doc_marker"),
        ("Поликлиника ГКБ без номера.", "residual_doc_marker"),
        ("В анкете д/р 12/85.", "residual_identity_marker"),
        ("Год рождения: 85.", "residual_identity_marker"),
    ):
        with pytest.raises(GateBlockedError) as exc_info:
            gate.sanitize(blocked_text)
        assert exc_info.value.details["reason"] == expected_reason, blocked_text


def test_def046_relative_day_context_metric_titles_and_ball_declension() -> None:
    plan_start = datetime(2026, 5, 1, 8, 0, tzinfo=UTC)
    now = plan_start + timedelta(days=5)
    ctx = build_relative_day_context(
        now=now,
        plan_started_at=plan_start,
        period_days=30,
        plan_item_titles=("Обезболивающее",),
        taken=5,
        skipped=0,
        missed=0,
        adherence_rate=1.0,
        open_escalations=0,
        open_consultations=0,
        metrics=[
            (plan_start, "pain_0_10", 1.0, "баллы", "Уровень боли"),
            (plan_start + timedelta(days=1), "pain_0_10", 3.0, "баллы", "Уровень боли"),
            (plan_start + timedelta(days=2), "pain_0_10", 5.0, "баллы", "Уровень боли"),
            (plan_start + timedelta(days=3), "pain_0_10", 2.5, "баллы", "Уровень боли"),
        ],
        triage_events=[
            (plan_start + timedelta(days=4), "free_text", "urgent", "red_flag"),
        ],
        recent_checkins_count=3,
    )
    rendered = render_relative_day_context(ctx)
    assert "Уровень боли 1 балл" in rendered
    assert "Уровень боли 3 балла" in rendered
    assert "Уровень боли 5 баллов" in rendered
    assert "Уровень боли 2.5 балла" in rendered
    assert "уровень «срочная помощь» (сообщение пациента, тревожные симптомы)" in rendered
    assert "pain_0_10" not in rendered
    assert "free_text" not in rendered
    assert "red_flag" not in rendered


def test_rec_a03_1_all_caps_two_word_fio_and_role_intro_redacted_without_breaking_med_abbrevs() -> (
    None
):
    gate = DeidentificationGate()

    for raw_text, forbidden in (
        ("ИВАНОВ СЕРГЕЙ", ("ИВАНОВ", "СЕРГЕЙ")),
        ("СЕРГЕЙ ИВАНОВ", ("СЕРГЕЙ", "ИВАНОВ")),
        ("Пациент ИВАНОВ СЕРГЕЙ обратился с вопросом.", ("ИВАНОВ", "СЕРГЕЙ")),
        ("Врач ПЕТРОВА ЕЛЕНА провела осмотр.", ("ПЕТРОВА", "ЕЛЕНА")),
        ("Доктор СМИРНОВ назначил контроль.", ("СМИРНОВ",)),
        ("Пациент КИМ ЕЛЕНА отмечает улучшение.", ("КИМ", "ЕЛЕНА")),
        ("ПАЦИЕНТ ИВАНОВ СЕРГЕЙ ПРОШЁЛ ПЛАНОВЫЙ ПРИЁМ.", ("ИВАНОВ", "СЕРГЕЙ")),
    ):
        payload = gate.sanitize(raw_text)
        assert "[PERSON_" in payload.sanitized_text, raw_text
        for token in forbidden:
            assert token not in payload.sanitized_text, (raw_text, token)

    for clean_text in (
        "АД 120/80, ЧСС 72, ЭКГ без отклонений.",
        "ОМС не указан. АД 130/85, ЧСС 76, ЭКГ в норме.",
        "Врач УЗИ и врач ЛФК провели плановый осмотр.",
        "КОНТРОЛЬ СИМПТОМОВ: АД 125/80, ЧСС 70, ЭКГ в норме.",
        "МЕДИЦИНСКИЙ ЦЕНТР: РЕЗУЛЬТАТЫ АНАЛИЗОВ БЕЗ ОТКЛОНЕНИЙ.",
    ):
        payload = gate.sanitize(clean_text)
        assert payload.replacement_count == 0, (clean_text, payload.placeholder_map)
        assert payload.sanitized_text == clean_text
