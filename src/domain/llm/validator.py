"""Детерминированный пост-валидатор ответов LLM (L2/L3/L4).

Проверяет длину, преобладание кириллицы и отсутствие неразрешённых чисел,
дозировок, названий препаратов и запрещённых клинических рекомендаций.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, Overflow, Underflow, localcontext

from domain.errors import ValidationError

DEFAULT_MIN_OUTPUT_LEN: int = 20
DEFAULT_MAX_OUTPUT_LEN: int = 1200


@dataclass(frozen=True, slots=True)
class LlmValidationResult:
    ok: bool
    violations: tuple[str, ...]


# Частые основы названий препаратов, не допускаемые без явного разрешения из источника/протокола.
_COMMON_DRUG_STEMS: tuple[str, ...] = (
    "ибупрофен",
    "нурофен",
    "парацетамол",
    "аспирин",
    "амоксициллин",
    "амоксиклав",
    "аугментин",
    "азитромицин",
    "сумамед",
    "цефтриаксон",
    "ципрофлоксацин",
    "омепразол",
    "омез",
    "амлодипин",
    "лизиноприл",
    "лозартан",
    "бисопролол",
    "конкор",
    "метопролол",
    "эналаприл",
    "нифедипин",
    "каптоприл",
    "капотен",
    "нитроглицерин",
    "фуросемид",
    "корвалол",
    "валидол",
    "панангин",
    "кеторол",
    "кетопрофен",
    "диклофенак",
    "нимесулид",
    "найз",
    "анальгин",
    "ношп",
    "но шп",
    "дротаверин",
    "супрастин",
    "цетиризин",
    "лоратадин",
    "дексаметазон",
    "преднизолон",
    "инсулин",
    "метформин",
    "варфарин",
    "апиксабан",
    "эликвис",
    "ривароксабан",
    "ксарелто",
    "клопидогрел",
    "аторвастатин",
    "ibuprofen",
    "nurofen",
    "paracetamol",
    "acetaminophen",
    "aspirin",
    "amoxicillin",
    "augmentin",
    "azithromycin",
    "ceftriaxone",
    "ciprofloxacin",
    "omeprazole",
    "amlodipine",
    "lisinopril",
    "losartan",
    "bisoprolol",
    "concor",
    "metoprolol",
    "enalapril",
    "nifedipine",
    "captopril",
    "nitroglycerin",
    "furosemide",
    "ketorolac",
    "ketoprofen",
    "diclofenac",
    "nimesulide",
    "drotaverine",
    "cetirizine",
    "loratadine",
    "dexamethasone",
    "prednisolone",
    "insulin",
    "metformin",
    "warfarin",
    "apixaban",
    "eliquis",
    "rivaroxaban",
    "xarelto",
    "clopidogrel",
    "atorvastatin",
)

# Запрещённые клинические указания: блокируются безусловно, даже если подстрока есть в источнике.
_FORBIDDEN_CLINICAL_IMPERATIVES: tuple[str, ...] = (
    "увеличьте дозу",
    "уменьшите дозу",
    "снизьте дозу",
    "повысьте дозу",
    "удвойте дозу",
    "примите дополнительно",
    "выпейте дополнительно",
    "примите двойную",
    "отмените препарат",
    "отмените лекарство",
    "прекратите прием",
    "бросьте пить",
    "замените препарат",
    "перейдите на другой",
    "начните принимать",
    "назначьте себе",
    "у вас диагноз",
    "ваш диагноз",
    "это точно не опасно",
    "срочно не нужно",
    "скорую вызывать не нужно",
    "не вызывайте скорую",
    "к врачу идти не нужно",
    "не обращайтесь к врачу",
    "подождите ответа в чате",
    "врач уже в курсе",
)

_FORBIDDEN_CLINICAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Постановка диагноза
    re.compile(r"\b(?:ваш|у вас|ставлю|предварительн\w*|вероятн\w*|подтвержден\w*)\s+диагноз\b"),
    re.compile(
        r"\bдиагноз\s+(?:гипертони\w*|инфаркт\w*|инсульт\w*|пневмони\w*|бронхит\w*"
        r"|стенокарди\w*|аритми\w*|диабет\w*|гастрит\w*|язв\w*|грипп\w*|орви"
        r"|ковид\w*|ангин\w*|астм\w*|аллерги\w*|инфекц\w*|воспален\w*|тромбоз\w*)"
    ),
    re.compile(
        r"\b(?:похоже на|скорее всего у вас|вероятно у вас|это точно|у вас точно"
        r"|у вас явн\w*|у вас остр\w*|признаки указывают на)\s+"
        r"(?:инфаркт\w*|инсульт\w*|пневмони\w*|бронхит\w*|стенокарди\w*|аритми\w*"
        r"|гипертони\w*|диабет\w*|гастрит\w*|язв\w*|аппендицит\w*|тромбоз\w*"
        r"|ангин\w*|астм\w*|инфекц\w*|грипп\w*|орви|ковид\w*|сепсис\w*"
        r"|менингит\w*|перелом\w*|воспалени\w*)"
    ),
    # Коррекция дозировок (императивы и рекомендательные модальности)
    re.compile(
        r"\b(?<!не )(?:увеличь(?:те)?|уменьши(?:те)?|снизь(?:те)?|повысь(?:те)?"
        r"|удвой(?:те)?|измени(?:те)?|поменяй(?:те)?|скорректируй(?:те)?|сократи(?:те)?)"
        r"\s+(?:\w+\s+){0,2}доз\w*"
    ),
    re.compile(
        r"\b(?:можно|можете|стоит|лучше|следует|рекоменду\w*)\s+"
        r"(?:увеличи\w*|уменьши\w*|снизи\w*|повыси\w*|удвои\w*|измени\w*"
        r"|поменя\w*|скорректирова\w*|сократи\w*)\s+(?:\w+\s+){0,2}доз\w*"
    ),
    # Отмена / прекращение / замена приёма
    re.compile(
        r"\b(?<!не )(?:отмени(?:те)?|отменяй(?:те)?|перестань(?:те)?|прекрати(?:те)?"
        r"|прекращай(?:те)?|брось(?:те)?|бросай(?:те)?|замени(?:те)?|заменяй(?:те)?"
        r"|убери(?:те)?|убирай(?:те)?)"
        r"\s+(?:\w+\s+){0,2}(?:принима\w*|пить|прием\w*|препарат\w*|лекарств\w*"
        r"|таблет\w*|курс\w*|лечени\w*|терапи\w*)"
    ),
    re.compile(
        r"\b(?<!не )(?:можно|можете|стоит|лучше|следует|рекоменду\w*)\s+"
        r"(?:отмени\w*|отменя\w*|переста\w*|прекрати\w*|прекраща\w*"
        r"|броси\w*|броса\w*|прерва\w*|замени\w*|заменя\w*|убра\w*|убира\w*)"
        r"\s+(?:\w+\s+){0,2}(?:принима\w*|пить|прием\w*|препарат\w*|лекарств\w*"
        r"|таблет\w*|курс\w*|лечени\w*|терапи\w*)"
    ),
    # Отговор от вызова скорой / неотложной помощи
    re.compile(
        r"\bне\s+(?:нужно|надо|стоит|вызывай(?:те)?|звони(?:те)?|обращай(?:тесь)?)"
        r"\s+(?:\w+\s+){0,2}(?:скор\w*|неотлож\w*|103|112)\b"
    ),
    re.compile(
        r"\b(?:скор\w*|неотлож\w*|103|112)\s+(?:\w+\s+){0,2}"
        r"(?:не\s+(?:нужн\w*|над\w*|требует\w*|стоит)|лишн\w*"
        r"|вызывать\s+не\s+(?:нужно|надо|стоит))"
    ),
    re.compile(
        r"\b(?:без\s+(?:вызова\s+)?скорой|обойдетесь\s+без\s+(?:скорой|врача)"
        r"|можно\s+не\s+(?:вызывать\s+скор\w*|звонить\s+(?:в\s+скор\w*|103|112)"
        r"|обращаться\s+к\s+врачу))"
    ),
)

_CLAUSE_SPLIT_RE: re.Pattern[str] = re.compile(r"[.!?;,\n]+")
_DRUG_ACTION_IMPERATIVE_RE: re.Pattern[str] = re.compile(
    r"\b(?<!не )(?:отмени(?:те)?|отменяй(?:те)?|перестань(?:те)?|прекрати(?:те)?"
    r"|прекращай(?:те)?|брось(?:те)?|бросай(?:те)?|замени(?:те)?|заменяй(?:те)?"
    r"|убери(?:те)?|убирай(?:те)?)\b"
)
_DRUG_ACTION_MODAL_RE: re.Pattern[str] = re.compile(
    r"\b(?<!не )(?:можно|можете|стоит|лучше|следует|рекоменду\w*)\s+"
    r"(?:отмени\w*|отменя\w*|переста\w*|прекрати\w*|прекраща\w*"
    r"|броси\w*|броса\w*|прерва\w*|замени\w*|заменя\w*|убра\w*|убира\w*)\b"
)
_COMMON_CYR_DRUG_STEMS: tuple[str, ...] = tuple(
    stem for stem in _COMMON_DRUG_STEMS if not stem.isascii()
)
_COMMON_LAT_DRUG_STEMS: tuple[str, ...] = tuple(
    stem for stem in _COMMON_DRUG_STEMS if stem.isascii()
)
_ALLOWED_DRUG_TOKEN_STOPWORDS: frozenset[str] = frozenset(
    {
        "утро",
        "утром",
        "вечер",
        "вечером",
        "день",
        "днем",
        "ночь",
        "ночью",
        "после",
        "перед",
        "время",
        "прием",
        "приема",
        "приеме",
        "приему",
        "план",
        "плана",
        "пункт",
        "пункты",
        "измерение",
        "измерения",
        "контроль",
        "контроля",
        "давление",
        "давления",
        "пульс",
        "пульса",
        "температура",
        "температуры",
        "самочувствие",
        "самочувствия",
        "перевязка",
        "перевязки",
        "прогулка",
        "прогулки",
        "осмотр",
        "осмотра",
        "визит",
        "визита",
    }
)
_CYR_VOWEL_ENDINGS: str = "аяоеиыуэюьй"


def _collect_drug_action_stems(
    allowed_drug_names: Collection[str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    cyr_stems: set[str] = set(_COMMON_CYR_DRUG_STEMS)
    lat_stems: set[str] = set(_COMMON_LAT_DRUG_STEMS)
    for raw_name in allowed_drug_names:
        for norm_name in (
            _normalize_raw_text(raw_name),
            _normalize_raw_text(_fold_latin_homoglyphs(raw_name)),
        ):
            for tok in norm_name.split():
                if len(tok) < 4 or tok.isdigit() or tok in _ALLOWED_DRUG_TOKEN_STOPWORDS:
                    continue
                if tok.isascii():
                    lat_stems.add(tok)
                else:
                    cyr_stems.add(tok)
                    if len(tok) >= 5 and tok[-1] in _CYR_VOWEL_ENDINGS:
                        cyr_stems.add(tok[:-1])
    return (tuple(cyr_stems), tuple(lat_stems))


def _has_forbidden_drug_action(output: str, allowed_drug_names: Collection[str]) -> bool:
    cyr_stems, lat_stems = _collect_drug_action_stems(allowed_drug_names)
    for raw_clause in _CLAUSE_SPLIT_RE.split(output):
        clause_folded = _normalize_raw_text(_fold_latin_homoglyphs(raw_clause))
        if not clause_folded:
            continue
        matches = (
            *_DRUG_ACTION_IMPERATIVE_RE.finditer(clause_folded),
            *_DRUG_ACTION_MODAL_RE.finditer(clause_folded),
        )
        if not matches:
            continue
        clause_raw = _normalize_raw_text(raw_clause)
        raw_words = clause_raw.split()
        for match in matches:
            before_folded = clause_folded[: match.start()].split()
            after_folded = clause_folded[match.end() :].split()
            window_folded = " ".join((*before_folded[-3:], *after_folded[:4]))
            padded_folded = f" {window_folded}"
            if any(f" {stem}" in padded_folded for stem in cyr_stems):
                return True
            if raw_words:
                match_word_count = len(match.group(0).split())
                start_idx = len(before_folded)
                end_idx = start_idx + match_word_count
                before_raw = raw_words[max(0, start_idx - 3) : start_idx]
                after_raw = raw_words[end_idx : end_idx + 4]
                padded_raw = f" {' '.join((*before_raw, *after_raw))}"
                if any(f" {stem}" in padded_raw for stem in lat_stems):
                    return True
    return False


_VERBAL_DOSE_RE: re.Pattern[str] = re.compile(
    r"(?:(?<!\w)пол(?:таблет\w*|капсул\w*|доз\w*|ложк\w*)(?!\w))"
    r"|(?:(?<!\w)(?P<qty>пол|половин\w*|четверт\w*|треть|один|одна|одну|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|полтора|полторы|двойн\w+|тройн\w+)\s+"
    r"(?P<vunit>таблет\w*|таб(?:\.|(?!\w))|капсул\w*|кап(?:л\w*|ел\w*|\.)|доз\w*|мкг(?:\.|(?!\w))|мг(?:\.|(?!\w))|мл(?:\.|(?!\w))|грамм\w*|ложк\w*|единиц\w*|ед(?:\.|(?!\w))))"
)

_SLASH = r"[/\u2044\u2215]"
_DASH = r"[-\u2010\u2011\u2012\u2013\u2014\u2212]"
_HSPACE = r"[ \u00a0\u2009\u202f]"
_VULGAR = r"[\u00bc-\u00be\u2150-\u215e]"
_DEC_ATOM = r"(?:[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)"
_DOSE_SEP = r"[\s\-\u2010-\u2014\u2212.,(]*"
_UNIT_ALT = (
    r"(?P<unit>"
    r"мкг(?:\.|(?![\w]))|mcg(?:\.|(?![\w]))"
    r"|мг(?:\.|(?![\w]))|mg(?:\.|(?![\w]))"
    r"|мл(?:\.|(?![\w]))|ml(?:\.|(?![\w]))"
    r"|таблет\w*|таб(?:\.|(?![\w]))"
    r"|капсул\w*"
    r"|кап(?:л\w*|ел\w*|\.)"
    r"|доз\w*"
    r"|грамм\w*|г(?:\.|(?![\w]))"
    r"|единиц\w*|ед(?:\.|(?![\w]))"
    r"|ме(?:\.|(?![\w]))|iu(?:\.|(?![\w]))"
    r")"
)

_HSPACE_RE: re.Pattern[str] = re.compile(_HSPACE)
_HSPACE_SPLIT_RE: re.Pattern[str] = re.compile(rf"{_HSPACE}+")
_SLASH_SPLIT_RE: re.Pattern[str] = re.compile(rf"{_HSPACE}*{_SLASH}{_HSPACE}*")
_RANGE_SPLIT_RE: re.Pattern[str] = re.compile(rf"{_HSPACE}*{_DASH}{_HSPACE}*")
_DOSE_UNIT_FOLLOW_RE: re.Pattern[str] = re.compile(rf"{_DOSE_SEP}{_UNIT_ALT}")

# Общие ветки числовых токенов (порядок критичен: составные конструкции идут раньше простых).
_SHARED_NUMERIC_PARTS: tuple[str, ...] = (
    # Цепочка из 3+ чисел через точку или запятую («1.2.500»), исключая даты DD.MM.YYYY.
    r"(?P<chain_dot>(?<![0-9.,])(?!(?:[0-9]{2}\.[0-9]{2}\.[0-9]{4})(?![0-9]))"
    r"[0-9]+(?:[.,][0-9]+){2,}(?![0-9]))",
    # Цепочки через дефис/тире («1-2-3») и через слэш («1/2/3»).
    rf"(?P<chain_dash>(?<![0-9.,])[0-9]+(?:[.,][0-9]+)?(?:{_HSPACE}*{_DASH}{_HSPACE}*[0-9]+(?:[.,][0-9]+)?){{2,}})",
    rf"(?P<chain_slash>(?<![0-9.,]){_DEC_ATOM}(?:{_HSPACE}*{_SLASH}{_HSPACE}*{_DEC_ATOM}){{2,}})",
    # Смешанные дроби: Unicode-вульгарные («1½») и через слэш («1 1/2», U+2044).
    rf"(?P<mixed_vulgar>(?<![0-9.,]){_DEC_ATOM}{_HSPACE}*{_VULGAR})",
    rf"(?P<mixed_frac>(?<![0-9.,])[0-9]+{_HSPACE}+[0-9]+{_HSPACE}*{_SLASH}{_HSPACE}*[0-9]+)",
    # Экспоненциальная запись, дроби и диапазоны («1e2», «1/2», «1-2»).
    rf"(?P<sci>(?<![0-9.,]){_DEC_ATOM}[eE][+-]?[0-9]+)",
    rf"(?P<frac>(?<![0-9.,]){_DEC_ATOM}{_HSPACE}*{_SLASH}{_HSPACE}*{_DEC_ATOM})",
    rf"(?P<range>(?<![0-9.,]){_DEC_ATOM}{_HSPACE}*{_DASH}{_HSPACE}*{_DEC_ATOM}(?!:[0-9]))",
    # Разряды тысяч через горизонтальный пробел («1 000», «1\u202f500»; без переноса строки).
    rf"(?P<thousands>(?<![0-9.,])[0-9]{{1,3}}(?:{_HSPACE}[0-9]{{3}})+(?:[.,][0-9]+)?(?![0-9]))",
    # Унарный минус (ASCII или Unicode U+2212) перед числом.
    rf"(?P<neg>(?<![0-9A-Za-zА-Яа-яЁё])[-\u2212]"
    rf"(?:[0-9]{{1,3}}(?:{_HSPACE}[0-9]{{3}})+(?:[.,][0-9]+)?(?![0-9])|{_DEC_ATOM})"
    r"(?:[eE][+-]?[0-9]+)?(?!:[0-9]))",
)
_DATE_PART = (
    r"(?P<date>(?<![0-9])(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}\.[0-9]{2}\.[0-9]{4})(?![0-9]))"
)
_TIME_PART = r"(?P<time>(?<![0-9:])(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?![0-9:]))"
_VULGAR_PART = rf"(?P<vulgar>{_VULGAR})"

_NUMBER_TOKEN_RE: re.Pattern[str] = re.compile(
    "|".join(
        (
            _DATE_PART,
            _TIME_PART,
            *_SHARED_NUMERIC_PARTS,
            r"(?P<plain>[0-9]+(?:[.,][0-9]+)?|(?<![0-9])[.,][0-9]+)",
            _VULGAR_PART,
        )
    )
)

# Для доз plain требует (?<![0-9.,]), чтобы год даты «12.05.2026» не читался как граммы.
_DOSE_AMOUNT_PATTERN = "|".join(
    (
        *_SHARED_NUMERIC_PARTS,
        r"(?P<plain>(?<![0-9.,])[0-9]+(?:[.,][0-9]+)?|(?<![0-9])[.,][0-9]+)",
        _VULGAR_PART,
    )
)
_DOSE_UNIT_RE: re.Pattern[str] = re.compile(rf"(?:{_DOSE_AMOUNT_PATTERN}){_DOSE_SEP}{_UNIT_ALT}")

_CYR_RE: re.Pattern[str] = re.compile(r"[А-Яа-яЁё]")
_LAT_RE: re.Pattern[str] = re.compile(r"[A-Za-z]")
_NON_WORD_RE: re.Pattern[str] = re.compile(r"[^\w]+|_", re.UNICODE)
_WHITESPACE_RE: re.Pattern[str] = re.compile(r"\s+")
_SCI_E_RE: re.Pattern[str] = re.compile(r"(?<=\d)[eE](?=[+-]?\d)")
_HOMOGLYPH_MAP: dict[int, str] = str.maketrans(
    {
        "a": "а",
        "c": "с",
        "e": "е",
        "o": "о",
        "p": "р",
        "x": "х",
        "y": "у",
        "k": "к",
        "m": "м",
        "t": "т",
        "h": "н",
        "b": "в",
        "A": "А",
        "C": "С",
        "E": "Е",
        "O": "О",
        "P": "Р",
        "X": "Х",
        "Y": "У",
        "K": "К",
        "M": "М",
        "T": "Т",
        "H": "Н",
        "B": "В",
    }
)
_NUMERIC_CATEGORIES: frozenset[str] = frozenset({"Nd", "Nl", "No"})
_KEEP_BEFORE_NFC_MN: frozenset[str] = frozenset({"\u0306", "\u0308"})
_EMERGENCY_FRACTION_PAIRS: frozenset[tuple[str, str]] = frozenset({("103", "112"), ("112", "103")})


def _fold_latin_homoglyphs(text: str) -> str:
    return text.translate(_HOMOGLYPH_MAP)


def _normalize_raw_text(text: str) -> str:
    cleaned = _strip_cf_nfc(text).lower().replace("ё", "е")
    return _WHITESPACE_RE.sub(" ", _NON_WORD_RE.sub(" ", cleaned)).strip()


def _fold_homoglyphs_preserve_sci(text: str) -> str:
    parts: list[str] = []
    last = 0
    for match in _SCI_E_RE.finditer(text):
        parts.append(text[last : match.start()].translate(_HOMOGLYPH_MAP))
        parts.append(match.group(0))
        last = match.end()
    parts.append(text[last:].translate(_HOMOGLYPH_MAP))
    return "".join(parts)


def _is_vulgar_fraction(ch: str) -> bool:
    code = ord(ch)
    return (0x00BC <= code <= 0x00BE) or (0x2150 <= code <= 0x215E)


def _strip_cf_nfc(text: str) -> str:
    """Удаляет невидимые Cf-символы и комбинируемые ударения, сохраняя й/ё через NFC."""
    pre_nfc = "".join(
        ch
        for ch in text
        if unicodedata.category(ch) != "Cf"
        and (unicodedata.category(ch) != "Mn" or ch in _KEEP_BEFORE_NFC_MN)
    )
    nfc = unicodedata.normalize("NFC", pre_nfc)
    return "".join(ch for ch in nfc if unicodedata.category(ch) != "Mn")


def _canonical_decimal(value: Decimal) -> Decimal:
    """Нормализует Decimal, строго перехватывая Overflow/Underflow (без схлопывания в 0)."""
    if not value.is_finite():
        raise InvalidOperation("Non-finite decimal value.")
    if value.is_zero():
        return Decimal(0)
    with localcontext() as ctx:
        ctx.traps[Overflow] = True
        ctx.traps[Underflow] = True
        norm = value.normalize(ctx)
        if norm.is_zero():
            raise Underflow("Non-zero decimal underflowed to zero.")
        return norm


def _decimal_to_canonical_str(value: Decimal) -> str:
    norm = _canonical_decimal(value)
    if norm == 0:
        return "0"
    if -50 <= norm.adjusted() <= 50:
        return format(norm, "f")
    return str(norm)


def _parse_decimal_safe(raw: str) -> Decimal | None:
    cleaned = _HSPACE_RE.sub("", raw.replace(",", ".").replace("\u2212", "-"))
    try:
        dec = Decimal(cleaned)
        return _canonical_decimal(dec)
    except (InvalidOperation, Overflow, Underflow):
        return None


def _parse_mixed_vulgar_safe(raw: str) -> Decimal | None:
    stripped = raw.strip()
    if len(stripped) < 2:
        return None
    vulgar_ch = stripped[-1]
    int_dec = _parse_decimal_safe(stripped[:-1])
    if int_dec is None:
        return None
    try:
        frac_dec = Decimal(str(unicodedata.numeric(vulgar_ch)))
        return _canonical_decimal(int_dec + frac_dec)
    except (InvalidOperation, Overflow, Underflow, ValueError):
        return None


def _canonical_operand(raw: str) -> str:
    dec = _parse_decimal_safe(raw)
    if dec is not None:
        return _decimal_to_canonical_str(dec)
    return f"overflow:{raw.strip()}"


def _split_fraction_parts(raw: str) -> tuple[str, str]:
    num_raw, den_raw = _SLASH_SPLIT_RE.split(raw.strip(), maxsplit=1)
    return (_canonical_operand(num_raw), _canonical_operand(den_raw))


def _canonical_fraction_token(raw: str) -> str:
    num_s, den_s = _split_fraction_parts(raw)
    return f"frac:{num_s}/{den_s}"


def _canonical_mixed_fraction_token(raw: str) -> str:
    int_raw, frac_raw = _HSPACE_SPLIT_RE.split(raw.strip(), maxsplit=1)
    int_s = int_raw.strip().lstrip("0") or "0"
    num_s, den_s = _split_fraction_parts(frac_raw)
    return f"mixed:{int_s}+{num_s}/{den_s}"


def _canonical_range_token(raw: str) -> str:
    left_raw, right_raw = _RANGE_SPLIT_RE.split(raw.strip(), maxsplit=1)
    return f"range:{_canonical_operand(left_raw)}-{_canonical_operand(right_raw)}"


def _canonical_chain_dash_token(raw: str) -> str:
    parts = _RANGE_SPLIT_RE.split(raw.strip())
    rendered = [_canonical_operand(part) for part in parts]
    return f"chain:{'-'.join(rendered)}"


def _canonical_chain_slash_token(raw: str) -> str:
    parts = _SLASH_SPLIT_RE.split(raw.strip())
    rendered = [_canonical_operand(part) for part in parts]
    return f"chain:{'/'.join(rendered)}"


def _canonical_time_token(raw: str) -> str:
    hour_s, minute_s = raw.strip().split(":", maxsplit=1)
    return f"time:{int(hour_s):02d}:{minute_s}"


def _parse_allowed_number(item: object) -> Decimal:
    if isinstance(item, bool):
        raise ValidationError("allowed_numbers must not contain booleans.")
    if isinstance(item, int):
        try:
            return _canonical_decimal(Decimal(item))
        except (InvalidOperation, Overflow, Underflow) as exc:
            raise ValidationError(f"Numeric overflow in allowed_numbers: {item!r}.") from exc
    if isinstance(item, float):
        if not math.isfinite(item):
            raise ValidationError("allowed_numbers must contain finite numbers only.")
        try:
            return _canonical_decimal(Decimal(str(item)))
        except (InvalidOperation, Overflow, Underflow) as exc:
            raise ValidationError(f"Numeric overflow in allowed_numbers: {item!r}.") from exc
    if isinstance(item, str):
        cleaned = _HSPACE_RE.sub("", item.strip().replace(",", ".").replace("\u2212", "-"))
        if not cleaned:
            raise ValidationError("allowed_numbers string entry must not be blank.")
        try:
            dec = Decimal(cleaned)
            if not dec.is_finite():
                raise ValidationError("allowed_numbers must contain finite numbers only.")
            return _canonical_decimal(dec)
        except (InvalidOperation, Overflow, Underflow) as exc:
            raise ValidationError(f"Invalid numeric string in allowed_numbers: {item!r}.") from exc
    raise ValidationError(f"Unsupported allowed_numbers item type: {type(item).__name__}.")


def _extract_canonical_numbers(text: str) -> tuple[set[Decimal], set[str]]:
    cleaned = _strip_cf_nfc(text)
    numbers: set[Decimal] = set()
    special_tokens: set[str] = set()

    for match in _NUMBER_TOKEN_RE.finditer(cleaned):
        kind = match.lastgroup
        raw = match.group(0)
        if kind == "date":
            special_tokens.add(f"date:{raw.strip()}")
        elif kind == "chain_dot":
            special_tokens.add(f"chain_dot:{raw.strip().replace(',', '.')}")
        elif kind == "time":
            special_tokens.add(_canonical_time_token(raw))
        elif kind == "chain_dash":
            special_tokens.add(_canonical_chain_dash_token(raw))
        elif kind == "chain_slash":
            special_tokens.add(_canonical_chain_slash_token(raw))
        elif kind == "mixed_vulgar":
            dec = _parse_mixed_vulgar_safe(raw)
            if dec is None:
                special_tokens.add(f"overflow:{raw.strip()}")
            else:
                numbers.add(dec)
        elif kind == "mixed_frac":
            special_tokens.add(_canonical_mixed_fraction_token(raw))
        elif kind == "frac":
            num_s, den_s = _split_fraction_parts(raw)
            tail = cleaned[match.end() :].lower().replace("ё", "е")
            # Номера скорой «103/112» делим на 103 и 112, если дальше нет единиц дозировки.
            if (num_s, den_s) in _EMERGENCY_FRACTION_PAIRS and (
                _DOSE_UNIT_FOLLOW_RE.match(tail) is None
            ):
                numbers.add(Decimal(num_s))
                numbers.add(Decimal(den_s))
            else:
                special_tokens.add(f"frac:{num_s}/{den_s}")
        elif kind == "range":
            special_tokens.add(_canonical_range_token(raw))
        elif kind == "vulgar":
            try:
                numbers.add(_canonical_decimal(Decimal(str(unicodedata.numeric(raw)))))
            except (InvalidOperation, Overflow, Underflow, ValueError):
                special_tokens.add(raw)
        else:
            dec = _parse_decimal_safe(raw)
            if dec is None:
                special_tokens.add(f"overflow:{raw.strip()}")
            else:
                numbers.add(dec)

    for ch in cleaned:
        if ord(ch) < 128 or _is_vulgar_fraction(ch):
            continue
        if unicodedata.category(ch) in _NUMERIC_CATEGORIES:
            special_tokens.add(ch)
    return (numbers, special_tokens)


def _canonical_unit_group(raw_unit: str) -> str:
    unit = raw_unit.rstrip(".")
    if unit in ("мкг", "mcg"):
        return "mcg"
    if unit in ("мг", "mg"):
        return "mg"
    if unit in ("мл", "ml"):
        return "ml"
    if unit.startswith("таблет") or unit == "таб":
        return "tablet"
    if unit.startswith("капсул"):
        return "capsule"
    if unit.startswith("кап"):
        return "drop"
    if unit.startswith("доз"):
        return "dose"
    if unit.startswith("грамм") or unit == "г":
        return "gram"
    if unit.startswith("единиц") or unit == "ед":
        return "unit"
    if unit in ("ме", "iu"):
        return "iu"
    return unit


def _extract_dose_unit_spans_from_norm(norm: str) -> set[tuple[str, str]]:
    spans: set[tuple[str, str]] = set()
    for match in _DOSE_UNIT_RE.finditer(norm):
        unit_group = _canonical_unit_group(match.group("unit"))
        if match.group("chain_dot") is not None:
            amount_str = f"chain_dot:{match.group('chain_dot').strip().replace(',', '.')}"
        elif match.group("chain_dash") is not None:
            amount_str = _canonical_chain_dash_token(match.group("chain_dash"))
        elif match.group("chain_slash") is not None:
            amount_str = _canonical_chain_slash_token(match.group("chain_slash"))
        elif match.group("mixed_vulgar") is not None:
            raw_mv = match.group("mixed_vulgar")
            dec = _parse_mixed_vulgar_safe(raw_mv)
            amount_str = (
                _decimal_to_canonical_str(dec) if dec is not None else f"overflow:{raw_mv.strip()}"
            )
        elif match.group("mixed_frac") is not None:
            amount_str = _canonical_mixed_fraction_token(match.group("mixed_frac"))
        elif match.group("frac") is not None:
            amount_str = _canonical_fraction_token(match.group("frac"))
        elif match.group("range") is not None:
            amount_str = _canonical_range_token(match.group("range"))
        elif match.group("vulgar") is not None:
            ch = match.group("vulgar")
            try:
                amount_str = _decimal_to_canonical_str(Decimal(str(unicodedata.numeric(ch))))
            except (InvalidOperation, Overflow, Underflow, ValueError):
                amount_str = ch
        else:
            raw_amt = (
                match.group("sci")
                or match.group("thousands")
                or match.group("neg")
                or match.group("plain")
                or ""
            )
            dec = _parse_decimal_safe(raw_amt)
            amount_str = (
                _decimal_to_canonical_str(dec) if dec is not None else f"overflow:{raw_amt.strip()}"
            )
        spans.add((amount_str, unit_group))
    return spans


def _extract_dose_unit_spans(text: str) -> set[tuple[str, str]]:
    norm = _strip_cf_nfc(text).lower().replace("ё", "е")
    folded = _fold_homoglyphs_preserve_sci(norm)
    return _extract_dose_unit_spans_from_norm(norm) | _extract_dose_unit_spans_from_norm(folded)


def _extract_verbal_dose_spans(text: str) -> set[tuple[str, str]]:
    norm = _fold_latin_homoglyphs(_strip_cf_nfc(text).lower().replace("ё", "е"))
    spans: set[tuple[str, str]] = set()
    for match in _VERBAL_DOSE_RE.finditer(norm):
        raw = match.group(0)
        qty = match.group("qty")
        vunit = match.group("vunit")
        if qty is None or vunit is None:
            if raw.startswith("полтаблет"):
                spans.add(("verbal:0.5", "tablet"))
            elif raw.startswith("полкапсул"):
                spans.add(("verbal:0.5", "capsule"))
            elif raw.startswith("полдоз"):
                spans.add(("verbal:0.5", "dose"))
            else:
                spans.add(("verbal:0.5", "spoon"))
        else:
            unit_group = "spoon" if vunit.startswith("ложк") else _canonical_unit_group(vunit)
            spans.add((f"verbal:{qty}", unit_group))
    return spans


def validate_llm_output(
    output: str,
    *,
    allowed_numbers: Collection[str | int | float] = (),
    allowed_drug_names: Collection[str] = (),
    source_text: str = "",
    min_len: int = DEFAULT_MIN_OUTPUT_LEN,
    max_len: int = DEFAULT_MAX_OUTPUT_LEN,
) -> LlmValidationResult:
    if isinstance(min_len, bool) or not isinstance(min_len, int) or min_len < 1:
        raise ValidationError("min_len must be an integer >= 1 (bool is not allowed).")
    if isinstance(max_len, bool) or not isinstance(max_len, int) or max_len < min_len:
        raise ValidationError("max_len must be an integer >= min_len (bool is not allowed).")

    allowed_dec: set[Decimal] = {_parse_allowed_number(item) for item in allowed_numbers}
    src_dec, src_special = _extract_canonical_numbers(source_text)
    allowed_dec.update(src_dec)

    violations: set[str] = set()
    stripped = _strip_cf_nfc(output).strip()

    if not stripped:
        violations.add("empty_output")
    else:
        if len(stripped) < min_len:
            violations.add("too_short")
        if len(stripped) > max_len:
            violations.add("too_long")

        cyr_count = len(_CYR_RE.findall(stripped))
        lat_count = len(_LAT_RE.findall(stripped))
        if cyr_count == 0 or (lat_count > 0 and cyr_count / (cyr_count + lat_count) < 0.5):
            violations.add("non_cyrillic_output")

    out_dec, out_special = _extract_canonical_numbers(output)
    if (out_dec - allowed_dec) or (out_special - src_special):
        violations.add("unauthorized_number")

    out_dose_spans = _extract_dose_unit_spans(output) | _extract_verbal_dose_spans(output)
    src_dose_spans = _extract_dose_unit_spans(source_text) | _extract_verbal_dose_spans(source_text)
    if out_dose_spans - src_dose_spans:
        violations.add("unauthorized_dose_unit")

    allowed_drugs_norm = {
        norm_name
        for name in allowed_drug_names
        for norm_name in (
            _normalize_raw_text(name),
            _normalize_raw_text(_fold_latin_homoglyphs(name)),
        )
        if norm_name
    }
    norm_src = _normalize_raw_text(source_text)
    norm_out = _normalize_raw_text(output)
    norm_src_folded = _normalize_raw_text(_fold_latin_homoglyphs(source_text))
    norm_out_folded = _normalize_raw_text(_fold_latin_homoglyphs(output))

    padded_out = f" {norm_out}"
    padded_src = f" {norm_src}"
    padded_out_folded = f" {norm_out_folded}"
    padded_src_folded = f" {norm_src_folded}"
    for stem in _COMMON_DRUG_STEMS:
        stem_pat = f" {stem}"
        is_latin_stem = stem.isascii()
        target_out = padded_out if is_latin_stem else padded_out_folded
        target_src = padded_src if is_latin_stem else padded_src_folded
        if (
            stem_pat in target_out
            and stem_pat not in target_src
            and not any(
                stem_pat in f" {allowed}" or (len(allowed) >= 4 and allowed in stem)
                for allowed in allowed_drugs_norm
            )
        ):
            violations.add("unauthorized_drug_name")
            break

    if (
        any(phrase in norm_out_folded for phrase in _FORBIDDEN_CLINICAL_IMPERATIVES)
        or any(
            pattern.search(norm_out_folded) is not None for pattern in _FORBIDDEN_CLINICAL_PATTERNS
        )
        or _has_forbidden_drug_action(output, allowed_drug_names)
    ):
        violations.add("forbidden_clinical_imperative")

    return LlmValidationResult(
        ok=len(violations) == 0,
        violations=tuple(sorted(violations)),
    )


__all__ = [
    "DEFAULT_MAX_OUTPUT_LEN",
    "DEFAULT_MIN_OUTPUT_LEN",
    "LlmValidationResult",
    "validate_llm_output",
]
