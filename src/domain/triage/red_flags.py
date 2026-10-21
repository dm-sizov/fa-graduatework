from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from domain.protocol.schema import SYSTEM_URGENT_MESSAGE_KEYS

_NON_WORD_RE: re.Pattern[str] = re.compile(r"[^\w]+|_", re.UNICODE)
_WHITESPACE_RE: re.Pattern[str] = re.compile(r"\s+")
_WORD_TOKEN_RE: re.Pattern[str] = re.compile(r"[^\W_]+", re.UNICODE)
_CLAUSE_SEP_RE: re.Pattern[str] = re.compile(r"[.!?;,\n\r—–]")
_KEEP_BEFORE_NFC_MN: frozenset[str] = frozenset({"\u0306", "\u0308"})
_LATIN_HOMOGLYPH_MAP: dict[int, str] = str.maketrans(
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
    }
)


def _clean_text_preserve_punct(text: str) -> str:
    pre_nfc = "".join(
        ch
        for ch in text
        if unicodedata.category(ch) != "Cf"
        and (unicodedata.category(ch) != "Mn" or ch in _KEEP_BEFORE_NFC_MN)
    )
    nfc = unicodedata.normalize("NFC", pre_nfc)
    without_mn = "".join(ch for ch in nfc if unicodedata.category(ch) != "Mn")
    return (
        without_mn.lower().replace("ё", "е").replace("\u00eb", "е").translate(_LATIN_HOMOGLYPH_MAP)
    )


def normalize_ru_text(text: str) -> str:
    cleaned = _clean_text_preserve_punct(text)
    spaced = _NON_WORD_RE.sub(" ", cleaned)
    return _WHITESPACE_RE.sub(" ", spaced).strip()


def _tokenize_with_separators(
    cleaned: str,
) -> tuple[
    tuple[str, ...],
    tuple[bool, ...],
    tuple[tuple[int, int], ...],
    tuple[tuple[int, int], ...],
]:
    tokens: list[str] = []
    sep_before: list[bool] = []
    cleaned_spans: list[tuple[int, int]] = []
    norm_spans: list[tuple[int, int]] = []
    prev_end = 0
    norm_pos = 0
    for match in _WORD_TOKEN_RE.finditer(cleaned):
        tok = match.group(0)
        if not tokens:
            sep = True
        else:
            sep = _CLAUSE_SEP_RE.search(cleaned, prev_end, match.start()) is not None
        tokens.append(tok)
        sep_before.append(sep)
        cleaned_spans.append((match.start(), match.end()))
        if norm_pos > 0:
            norm_pos += 1
        norm_spans.append((norm_pos, norm_pos + len(tok)))
        norm_pos += len(tok)
        prev_end = match.end()
    return (tuple(tokens), tuple(sep_before), tuple(cleaned_spans), tuple(norm_spans))


def _char_span_to_token_range(
    spans: tuple[tuple[int, int], ...],
    start: int,
    end: int,
) -> tuple[int, int] | None:
    tok_start: int | None = None
    tok_end: int | None = None
    for idx, (s, e) in enumerate(spans):
        if e > start and s < end:
            if tok_start is None:
                tok_start = idx
            tok_end = idx + 1
    if tok_start is None or tok_end is None:
        return None
    return (tok_start, tok_end)


_CLAUSE_BREAK_TOKENS: frozenset[str] = frozenset({"но", "а", "однако", "зато", "и", "или", "либо"})

_PRE_NEG_STANDALONE: frozenset[str] = frozenset(
    {
        "нет",
        "без",
        "никакой",
        "никакого",
        "никаких",
        "никакую",
        "никакие",
        "никаким",
        "никакими",
        "отсутствует",
        "отсутствуют",
        "отсутствие",
        "отрицаю",
        "отрицает",
        "исключаю",
        "исключено",
        "исключена",
    }
)

_NEG_VERBS: frozenset[str] = frozenset(
    {
        "беспокоит",
        "беспокоят",
        "беспокоила",
        "беспокоил",
        "беспокоили",
        "болит",
        "болят",
        "болела",
        "болел",
        "болело",
        "болели",
        "было",
        "была",
        "были",
        "был",
        "бывает",
        "бывают",
        "наблюдаю",
        "наблюдается",
        "наблюдаются",
        "наблюдал",
        "наблюдала",
        "отмечаю",
        "отмечается",
        "отмечаются",
        "отмечал",
        "отмечала",
        "чувствую",
        "чувствовал",
        "чувствовала",
        "ощущаю",
        "ощущал",
        "ощущала",
        "испытываю",
        "испытывал",
        "испытывала",
        "замечаю",
        "замечал",
        "замечала",
        "заметил",
        "заметила",
        "мучает",
        "мучают",
        "тревожит",
        "тревожат",
        "имею",
        "имеется",
        "имеются",
        "вижу",
        "видел",
        "видела",
        "подтверждаю",
        "терял",
        "теряла",
        "теряю",
        "падал",
        "падала",
        "падаю",
        "жалуюсь",
        "страдаю",
        "кровит",
        "кровоточит",
        "отекает",
        "отекают",
        "отекло",
        "отек",
        "отекли",
        "опухло",
        "опухли",
        "разошелся",
        "разошлись",
        "расходится",
        "расходятся",
        "рвет",
        "тошнит",
    }
)

_POST_NEG_STANDALONE: frozenset[str] = frozenset(
    {
        "отсутствует",
        "отсутствуют",
        "исключено",
        "исключена",
        "исключены",
        "отрицаю",
        "отрицает",
        "негативно",
    }
)

_POST_NET_TRAILING_OK: frozenset[str] = frozenset(
    {
        "сейчас",
        "уже",
        "вообще",
        "совсем",
        "больше",
        "сегодня",
        "пока",
    }
)

_DISTANT_PAST_BIGRAMS: frozenset[tuple[str, str]] = frozenset(
    {
        ("прошлом", "году"),
        ("лет", "назад"),
        ("год", "назад"),
        ("года", "назад"),
        ("в", "детстве"),
    }
)


def _is_span_negated(
    tokens: tuple[str, ...],
    sep_before: tuple[bool, ...],
    tok_start: int,
    tok_end: int,
) -> bool:
    pre_rev: list[str] = []
    idx = tok_start - 1
    while idx >= 0 and len(pre_rev) < 4:
        if sep_before[idx + 1] or tokens[idx] in _CLAUSE_BREAK_TOKENS:
            break
        pre_rev.append(tokens[idx])
        idx -= 1
    pre_tokens = list(reversed(pre_rev))

    if pre_tokens:
        if any(tok in _PRE_NEG_STANDALONE for tok in pre_tokens):
            return True
        if pre_tokens[-1] == "не":
            return True
        for i, tok in enumerate(pre_tokens):
            if tok == "не" and i + 1 < len(pre_tokens) and pre_tokens[i + 1] in _NEG_VERBS:
                return True
            if i + 1 < len(pre_tokens) and (tok, pre_tokens[i + 1]) in _DISTANT_PAST_BIGRAMS:
                return True

    post_tokens: list[str] = []
    idx = tok_end
    while idx < len(tokens) and len(post_tokens) < 4:
        if sep_before[idx] or tokens[idx] in _CLAUSE_BREAK_TOKENS:
            break
        post_tokens.append(tokens[idx])
        idx += 1

    if post_tokens:
        if any(tok in _POST_NEG_STANDALONE for tok in post_tokens):
            return True
        for i, tok in enumerate(post_tokens):
            if tok == "не" and i + 1 < len(post_tokens) and post_tokens[i + 1] in _NEG_VERBS:
                return True
            if tok == "нет":
                abs_next = tok_end + i + 1
                trailing_ok = True
                while abs_next < len(tokens):
                    if sep_before[abs_next] or tokens[abs_next] in _CLAUSE_BREAK_TOKENS:
                        break
                    if tokens[abs_next] not in _POST_NET_TRAILING_OK:
                        trailing_ok = False
                        break
                    abs_next += 1
                if trailing_ok:
                    return True

    return False


_BP_PAIR_RE: re.Pattern[str] = re.compile(
    r"(?<!\d)(?P<sys>\d{2,3})\s*(?:/|на)\s*(?P<dia>\d{2,3})(?!\d)"
)
_BP_SINGLE_RE: re.Pattern[str] = re.compile(
    r"\b(?:давлени\w*|верхн\w*\s+давлени\w*|систолич\w*|ад)"
    r"(?:\s+(?!ниже\b|меньше\b|менее\b)[а-я]+){0,3}"
    r"[: \-–—=,\s]+(?P<val>\d{2,3})(?!\d)"
)
_TEMP_RE: re.Pattern[str] = re.compile(
    r"\b(?:температур\w*|темп|жар)"
    r"(?:\s+(?!ниже\b|меньше\b|менее\b|пульс\w*\b|давлени\w*\b|ад\b)[а-я]+){0,3}"
    r"[: \-–—=,\s]+(?P<whole>\d{2})(?:[.,](?P<frac>\d{1,2}))?(?!\d)"
)
_TEMP_REV_RE: re.Pattern[str] = re.compile(
    r"(?<!\d)(?P<whole>\d{2})(?:[.,](?P<frac>\d{1,2}))?"
    r"(?:\s*(?:°\s*[cс]?|град\w*))?"
    r"[: \-–—=,\s]+(?:(?!пульс\w*\b|давлени\w*\b|ад\b)[а-я]+\s+){0,2}"
    r"(?:температур\w*|темп|жар)\b"
)
_TEMP_FOLLOWING_NUM_RE: re.Pattern[str] = re.compile(r"^[: \-–—=,\s]+\d{2}(?:[.,]\d{1,2})?(?!\d)")

_NON_BP_PREFIX_TOKENS: frozenset[str] = frozenset(
    {
        "дом",
        "д",
        "кв",
        "квартира",
        "квартиры",
        "корп",
        "корпус",
        "стр",
        "строение",
        "офис",
        "каб",
        "кабинет",
        "палата",
        "ул",
        "улица",
        "пр",
        "проспект",
        "пер",
        "переулок",
        "адрес",
        "индекс",
        "доза",
        "дозировка",
        "дозировки",
        "дозу",
        "дозы",
        "таблетка",
        "таблетки",
        "таб",
        "капсула",
        "капсулы",
        "ингалятор",
        "спрей",
        "препарат",
        "препарата",
        "лекарство",
        "лекарства",
        "размер",
        "рост",
        "вес",
        "шина",
        "резина",
        "экран",
        "разрешение",
        "масштаб",
        "номер",
        "код",
        "артикул",
        "модель",
        "версия",
        "страница",
    }
)
_BP_CONTEXT_TOKENS: frozenset[str] = frozenset(
    {
        "давление",
        "давления",
        "давлением",
        "ад",
        "тонометр",
        "тонометре",
        "систолическое",
        "верхнее",
    }
)
_NON_BP_SUFFIX_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:мг|мкг|мл|гр|кг|см|км|руб|шт|табл|капс|доз\w*|этаж\w*|кв\b|г\b|л\b|р\b|[₽%])"
)
_NON_TEMP_PREFIX_TOKENS: frozenset[str] = frozenset(
    {
        "пульс",
        "пульса",
        "давление",
        "давления",
        "ад",
        "возраст",
        "дом",
        "д",
        "кв",
        "доза",
        "дозировка",
        "вес",
        "рост",
        "размер",
        "шаг",
        "шагов",
        "минут",
        "часов",
        "дней",
        "лет",
    }
)


_BP_PREFIX_SEP_RE: re.Pattern[str] = re.compile(
    r"[,;!?\n\r—–]|(?<!\bкв)(?<!\bд)(?<!\bул)(?<!\bкорп)(?<!\bстр)(?<!\bкаб)(?<!\bпр)(?<!\bпер)(?<!\bтаб)\."
)


def _is_non_bp_context(cleaned: str, start: int, end: int) -> bool:
    if _NON_BP_SUFFIX_RE.match(cleaned[end:]):
        return True
    prefix_slice = cleaned[max(0, start - 40) : start]
    clause_parts = _BP_PREFIX_SEP_RE.split(prefix_slice)
    local_prefix = clause_parts[-1]
    if "№" in local_prefix or "#" in local_prefix:
        return True
    prev_tokens = _WORD_TOKEN_RE.findall(local_prefix)
    if not prev_tokens:
        return False
    tail = prev_tokens[-2:]
    if any(tok in _BP_CONTEXT_TOKENS for tok in tail):
        return False
    return any(tok in _NON_BP_PREFIX_TOKENS for tok in tail)


def _is_non_temp_rev_context(cleaned: str, start: int, end: int) -> bool:
    if _TEMP_FOLLOWING_NUM_RE.match(cleaned[end:]):
        return True
    prefix_slice = cleaned[max(0, start - 30) : start]
    local_prefix = _CLAUSE_SEP_RE.split(prefix_slice)[-1]
    prev_tokens = _WORD_TOKEN_RE.findall(local_prefix)
    return bool(prev_tokens and prev_tokens[-1] in _NON_TEMP_PREFIX_TOKENS)


def _detect_numeric_red_flags(
    cleaned_raw: str,
    tokens: tuple[str, ...],
    sep_before: tuple[bool, ...],
    cleaned_spans: tuple[tuple[int, int], ...],
) -> list[tuple[str, str]]:
    """Выявляет опасные числовые значения АД (>=180/120) и температуры (>=39.0) в тексте."""
    found: list[tuple[str, str]] = []

    for match in _BP_PAIR_RE.finditer(cleaned_raw):
        if _is_non_bp_context(cleaned_raw, match.start(), match.end()):
            continue
        sys_val = int(match.group("sys"))
        dia_val = int(match.group("dia"))
        if (
            sys_val > dia_val
            and 90 <= sys_val <= 300
            and 40 <= dia_val <= 200
            and (sys_val >= 180 or dia_val >= 120)
        ):
            tok_range = _char_span_to_token_range(cleaned_spans, match.start(), match.end())
            if tok_range is not None and _is_span_negated(
                tokens, sep_before, tok_range[0], tok_range[1]
            ):
                continue
            found.append(("urgent_chest_pain", f"давление {sys_val}/{dia_val}"))

    for match in _BP_SINGLE_RE.finditer(cleaned_raw):
        val = int(match.group("val"))
        if 180 <= val <= 300:
            tok_range = _char_span_to_token_range(cleaned_spans, match.start(), match.end())
            if tok_range is not None and _is_span_negated(
                tokens, sep_before, tok_range[0], tok_range[1]
            ):
                continue
            found.append(("urgent_chest_pain", f"давление {val}"))

    for match in _TEMP_RE.finditer(cleaned_raw):
        whole = int(match.group("whole"))
        frac_raw = match.group("frac")
        temp_val = whole + (int(frac_raw) / (10 ** len(frac_raw))) if frac_raw else float(whole)
        if 39.0 <= temp_val <= 43.0:
            tok_range = _char_span_to_token_range(cleaned_spans, match.start(), match.end())
            if tok_range is not None and _is_span_negated(
                tokens, sep_before, tok_range[0], tok_range[1]
            ):
                continue
            found.append(("urgent_default", f"температура {temp_val:g}"))

    for match in _TEMP_REV_RE.finditer(cleaned_raw):
        if _is_non_temp_rev_context(cleaned_raw, match.start(), match.end()):
            continue
        whole = int(match.group("whole"))
        frac_raw = match.group("frac")
        temp_val = whole + (int(frac_raw) / (10 ** len(frac_raw))) if frac_raw else float(whole)
        if 39.0 <= temp_val <= 43.0:
            tok_range = _char_span_to_token_range(cleaned_spans, match.start(), match.end())
            if tok_range is not None and _is_span_negated(
                tokens, sep_before, tok_range[0], tok_range[1]
            ):
                continue
            found.append(("urgent_default", f"температура {temp_val:g}"))

    return found


def _phrase_matches(normalized_text: str, normalized_phrase: str) -> bool:
    if not normalized_text or not normalized_phrase:
        return False
    return f" {normalized_phrase} " in f" {normalized_text} "


def _has_unnegated_phrase_match(
    tokens: tuple[str, ...],
    sep_before: tuple[bool, ...],
    phrase_tokens: tuple[str, ...],
) -> bool:
    n = len(phrase_tokens)
    if n == 0 or n > len(tokens):
        return False
    for start in range(len(tokens) - n + 1):
        if tokens[start : start + n] == phrase_tokens and not _is_span_negated(
            tokens, sep_before, start, start + n
        ):
            return True
    return False


_GAP: str = r"(?:\s+(?!не\b|нет\b|без\b|никак\w*\b)[а-я]+){0,2}"

SYSTEM_RED_FLAG_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "urgent_chest_pain",
        "боль в груди",
        re.compile(
            r"\b(?:бол(?:ь|и|ит|ят|ел[аои]?|еть)|давит|сдавлива\w*|сжима\w*|жжет|жжени\w*"
            r"|колет|печет|тяжест\w*)" + _GAP + r"\s+груд(?:и|ь|н\w*)\b"
        ),
    ),
    (
        "urgent_chest_pain",
        "боль в груди",
        re.compile(
            r"\bгруд(?:и|ь|н\w*)" + _GAP + r"\s+(?:бол(?:ь|и|ит|ят|ел[аои]?)|давит|сдавлива\w*"
            r"|сжима\w*|жжет|колет|печет)\b"
        ),
    ),
    (
        "urgent_chest_pain",
        "нехватка воздуха",
        re.compile(
            r"\b(?:не\s+хвата\w*\s+воздух\w*|нехватк\w*\s+воздух\w*|задыха\w*"
            r"|(?:не\s+могу|не\s+получается|трудно|тяжело)\s+(?:(?:нормально|свободно|глубоко)\s+)?дышать"
            r"|сильн\w*\s+одышк\w*)\b"
        ),
    ),
    (
        "urgent_chest_pain",
        "потеря сознания",
        re.compile(r"\b(?:потер[яеию]\w*\s+сознани\w*|теря[юе]\w*\s+сознани\w*|обморок\w*)\b"),
    ),
    (
        "urgent_chest_pain",
        "неврологический красный флаг",
        re.compile(
            r"\b(?:перекосил\w*\s+лиц\w*|лиц\w*\s+перекосил\w*|наруш\w*\s+реч\w*|реч\w*\s+наруш\w*"
            r"|(?:отнял\w*|онемел\w*|неме\w*)\s+(?:половин\w*\s+)?(?:рук\w*|ног\w*|лиц\w*)"
            r"|судорог\w*)\b"
        ),
    ),
    (
        "urgent_bleeding",
        "шов разошелся",
        re.compile(
            r"\b(?:(?:разош\w*|расход\w*)" + _GAP + r"\s+(?:шов|шв\w*)"
            r"|(?:шов|шв\w*)" + _GAP + r"\s+(?:разош\w*|расход\w*))\b"
        ),
    ),
    (
        "urgent_bleeding",
        "кровотечение из раны",
        re.compile(
            r"\b(?:(?:кровит\w*|кровоточит\w*|кровотечени\w*)" + _GAP + r"\s+(?:ран\w*|шов|шв\w*)"
            r"|(?:ран\w*|шов|шв\w*)" + _GAP + r"\s+(?:кровит\w*|кровоточит\w*)"
            r"|(?:идет|течет|сочится|пошла|полилась)\s+кров\w*" + _GAP + r"\s+(?:ран\w*|шов|шв\w*)"
            r"|из\s+(?:ран\w*|шв\w*)" + _GAP + r"\s+(?:(?:идет|течет|пошла|полилась)\s+)?кров\w*"
            r"|кров\w*\s+из\s+(?:ран\w*|шв\w*)"
            r"|(?:сильн\w*|обильн\w*)\s+кровотечени\w*"
            r"|кров\w*\s+не\s+останавлива\w*)\b"
        ),
    ),
    (
        "urgent_bleeding",
        "рвота кровью",
        re.compile(
            r"\b(?:(?:рвет|рвот\w*|вырвал\w*)\s+(?:с\s+)?кров\w*"
            r"|(?:кашл\w*|откашлив\w*)\s+(?:с\s+)?кров\w*"
            r"|черн\w*\s+стул\w*)\b"
        ),
    ),
    (
        "urgent_bleeding",
        "гной из раны",
        re.compile(
            r"\b(?:гн[оа][ий]\w*" + _GAP + r"\s+(?:ран\w*|шов|шв\w*)"
            r"|(?:ран\w*|шов|шв\w*)" + _GAP + r"\s+гноит\w*)\b"
        ),
    ),
    (
        "urgent_allergy",
        "отек лица или горла",
        re.compile(
            r"\b(?:(?:отек\w*|опух\w*|распух\w*)"
            + _GAP
            + r"\s+(?:горл\w*|язык\w*|лиц\w*|губ\w*|век\w*|гортан\w*)"
            r"|(?:горл\w*|язык\w*|лиц\w*|губ\w*|век\w*|гортан\w*)"
            + _GAP
            + r"\s+(?:отек\w*|опух\w*|распух\w*)"
            r"|отек\w*\s+квинке|анафилакс\w*)\b"
        ),
    ),
    (
        "urgent_default",
        "экстренный симптом",
        re.compile(
            r"\b(?:(?:нестерпим\w*|невыносим\w*)\s+бол\w*"
            r"|(?:посинел\w*|сине\w*)\s+губ\w*|губ\w*\s+(?:посинел\w*|сине\w*)"
            r"|суицид\w*|хочу\s+умереть)\b"
        ),
    ),
)

SYSTEM_RED_FLAG_CATALOG: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "urgent_chest_pain",
        (
            "не могу дышать",
            "задыхаюсь",
            "трудно дышать",
            "нехватка воздуха",
            "боль в груди",
            "давит в груди",
            "жжет в груди",
            "сдавливает грудь",
            "потерял сознание",
            "потеряла сознание",
            "обморок",
            "перекосило лицо",
            "нарушилась речь",
            "отнялась рука",
            "отнялась нога",
            "судороги",
            "давление 180",
            "давление 190",
            "давление 200",
            "давление 210",
            "давление 220",
        ),
    ),
    (
        "urgent_bleeding",
        (
            "сильное кровотечение",
            "обильное кровотечение",
            "кровь не останавливается",
            "рвота кровью",
            "кашель с кровью",
            "черный стул",
            "гной из раны",
            "шов разошелся",
            "кровотечение из шва",
        ),
    ),
    (
        "urgent_allergy",
        (
            "отек горла",
            "отек языка",
            "отек лица",
            "отек губ",
            "опухло горло",
            "опухло лицо",
            "отек квинке",
            "анафилаксия",
        ),
    ),
    (
        "urgent_default",
        (
            "нестерпимая боль",
            "очень высокая температура",
            "температура 40",
            "температура 41",
            "посинели губы",
            "суицид",
            "хочу умереть",
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class RedFlagMatch:
    matched: bool
    matched_phrases: tuple[str, ...]
    message_key: str | None
    source: Literal["system", "protocol", "both"] | None


def detect_red_flags(
    text: str,
    *,
    protocol_keywords: Sequence[str] = (),
) -> RedFlagMatch:
    cleaned = _clean_text_preserve_punct(text)
    tokens, sep_before, cleaned_spans, norm_spans = _tokenize_with_separators(cleaned)
    if not tokens:
        return RedFlagMatch(matched=False, matched_phrases=(), message_key=None, source=None)
    norm_text = " ".join(tokens)

    first_system_key: str | None = None
    matched_phrases: list[str] = []

    for msg_key, phrases in SYSTEM_RED_FLAG_CATALOG:
        for phrase in phrases:
            norm_phrase = normalize_ru_text(phrase)
            phrase_tokens = tuple(norm_phrase.split())
            if _has_unnegated_phrase_match(tokens, sep_before, phrase_tokens):
                if first_system_key is None:
                    first_system_key = msg_key
                matched_phrases.append(norm_phrase)

    for msg_key, label, pattern in SYSTEM_RED_FLAG_PATTERNS:
        for match in pattern.finditer(norm_text):
            tok_range = _char_span_to_token_range(norm_spans, match.start(), match.end())
            if tok_range is not None and _is_span_negated(
                tokens, sep_before, tok_range[0], tok_range[1]
            ):
                continue
            if first_system_key is None:
                first_system_key = msg_key
            matched_phrases.append(label)
            break

    for num_key, num_phrase in _detect_numeric_red_flags(
        cleaned, tokens, sep_before, cleaned_spans
    ):
        if first_system_key is None:
            first_system_key = num_key
        matched_phrases.append(num_phrase)

    protocol_matched = False
    for kw in protocol_keywords:
        norm_kw = normalize_ru_text(kw)
        kw_tokens = tuple(norm_kw.split())
        if kw_tokens and _has_unnegated_phrase_match(tokens, sep_before, kw_tokens):
            protocol_matched = True
            matched_phrases.append(norm_kw)

    if first_system_key is None and not protocol_matched:
        return RedFlagMatch(matched=False, matched_phrases=(), message_key=None, source=None)

    resolved_key = (
        first_system_key
        if first_system_key is not None and first_system_key in SYSTEM_URGENT_MESSAGE_KEYS
        else "urgent_default"
    )
    source: Literal["system", "protocol", "both"]
    if first_system_key is not None and protocol_matched:
        source = "both"
    elif first_system_key is not None:
        source = "system"
    else:
        source = "protocol"

    return RedFlagMatch(
        matched=True,
        matched_phrases=tuple(dict.fromkeys(matched_phrases)),
        message_key=resolved_key,
        source=source,
    )


StopTopicCategory = Literal["dosage", "drug_change", "lab_or_diagnosis"]

SYSTEM_STOP_TOPIC_CATALOG: tuple[tuple[StopTopicCategory, tuple[str, ...]], ...] = (
    (
        "dosage",
        (
            "увеличить дозу",
            "увеличить дозировку",
            "уменьшить дозу",
            "уменьшить дозировку",
            "снизить дозу",
            "снизить дозировку",
            "повысить дозу",
            "повысить дозировку",
            "поменять дозу",
            "поменять дозировку",
            "изменить дозу",
            "изменить дозировку",
            "какую дозу",
            "какая дозировка",
            "сколько пить",
            "сколько таблеток",
            "удвоить дозу",
            "двойную дозу",
        ),
    ),
    (
        "drug_change",
        (
            "можно отменить",
            "можно ли отменить",
            "отменить препарат",
            "отменить лекарство",
            "отменить таблетки",
            "отменить таблетку",
            "отменить курс",
            "бросить пить",
            "перестать пить",
            "прекратить прием",
            "чем заменить",
            "заменить препарат",
            "заменить лекарство",
            "заменить таблетки",
            "подобрать аналог",
            "другой препарат",
            "назначьте препарат",
            "какой антибиотик",
        ),
    ),
    (
        "lab_or_diagnosis",
        (
            "расшифруйте анализ",
            "расшифруйте анализы",
            "расшифровать анализ",
            "расшифровать анализы",
            "расшифруй анализ",
            "расшифруй анализы",
            "посмотрите анализ",
            "посмотрите анализы",
            "результаты анализов",
            "что значит анализ",
            "поставьте диагноз",
            "какой у меня диагноз",
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class StopTopicMatch:
    matched: bool
    category: StopTopicCategory | None
    matched_phrases: tuple[str, ...]
    message_key: str | None


def detect_stop_topic(text: str) -> StopTopicMatch:
    norm_text = normalize_ru_text(text)
    if not norm_text:
        return StopTopicMatch(matched=False, category=None, matched_phrases=(), message_key=None)

    first_category: StopTopicCategory | None = None
    matched_phrases: list[str] = []

    for category, phrases in SYSTEM_STOP_TOPIC_CATALOG:
        for phrase in phrases:
            norm_phrase = normalize_ru_text(phrase)
            if _phrase_matches(norm_text, norm_phrase):
                if first_category is None:
                    first_category = category
                matched_phrases.append(norm_phrase)

    if first_category is None:
        return StopTopicMatch(matched=False, category=None, matched_phrases=(), message_key=None)

    return StopTopicMatch(
        matched=True,
        category=first_category,
        matched_phrases=tuple(dict.fromkeys(matched_phrases)),
        message_key="dose_refusal",
    )


__all__ = [
    "SYSTEM_RED_FLAG_CATALOG",
    "SYSTEM_RED_FLAG_PATTERNS",
    "SYSTEM_STOP_TOPIC_CATALOG",
    "RedFlagMatch",
    "StopTopicCategory",
    "StopTopicMatch",
    "detect_red_flags",
    "detect_stop_topic",
    "normalize_ru_text",
]
