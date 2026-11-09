from __future__ import annotations

import asyncio
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from application.llm._pii_patterns import (
    ADJ_NAME_ENDINGS,
    BIRTH_DATE_CUE_RE,
    BIRTH_DATE_POST_RE,
    CA,
    CAP_WORD_RE,
    CATEGORY_RULES,
    CITY_CUE_RE,
    CL,
    CYR_WORD_RE,
    DIRECT_PERSON_RE,
    FLEETING_VOWEL_STEMS,
    HAS_CYR_VOWEL_RE,
    INTRO_NAME_RE,
    LOWER_FIO_NPS_RE,
    LOWER_FIO_SNP_RE,
    LOWER_PATR_STOP_WORDS,
    LOWER_TWO_PATR_RE,
    MULTI_CAP_RE,
    MULTI_UPPER_RE,
    NEXT_CYR_RE,
    NON_NAME_WORDS,
    NON_PATRONYMIC_WORDS,
    POST_BIRTH_MARKER_RE,
    PRE_SAT_TAG_RE,
    RES_DIGITS_RE,
    RES_DOC_RE,
    RES_ID_RE,
    RES_SERIES_CUE_RE,
    RES_SERIES_RE,
    RES_TOK_RE,
    SAT_TAG_RE,
    SURNAME_RE,
    TAG_RE,
    TWO_PATR_RE,
    UPPER_ADJ_SUFFIXES,
    UPPER_CYR_RE,
    UPPER_LAT_RE,
    UPPER_NON_NAME_WORDS,
    UPPER_SURNAME_RE,
)
from application.ports.llm import LlmPort, LlmRequest, LlmResponse, LlmRole, LlmTimeoutError
from domain.errors import GateBlockedError
from infrastructure.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DeidentifiedPayload:
    sanitized_text: str
    placeholder_map: Mapping[str, str]
    replacement_count: int
    counts_by_category: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class RelativeDayMetric:
    plan_day: int
    metric_key: str
    value: float
    unit: str
    title: str | None = None


@dataclass(frozen=True, slots=True)
class RelativeDayTriage:
    plan_day: int
    trigger: str
    level: str
    reason: str


@dataclass(frozen=True, slots=True)
class RelativeDayContext:
    plan_day: int
    period_days: int
    plan_item_titles: tuple[str, ...]
    taken: int
    skipped: int
    missed: int
    adherence_percent: int | None
    open_escalations: int
    open_consultations: int
    recent_metrics: tuple[RelativeDayMetric, ...]
    recent_triage: tuple[RelativeDayTriage, ...]
    recent_checkins_count: int


@dataclass(frozen=True, slots=True)
class GateInvocationResult:
    response: LlmResponse
    payload: DeidentifiedPayload


class _PlaceholderBook:
    def __init__(self, reserved_tags: frozenset[str] = frozenset()) -> None:
        self._reserved = reserved_tags
        self._by_val: dict[tuple[str, str], str] = {}
        self.to_raw: dict[str, str] = {}
        self._seq: dict[str, int] = {}
        self.counts: dict[str, int] = {}
        self.total: int = 0

    def tag(self, category: str, raw: str) -> str:
        key = (category, raw)
        tag = self._by_val.get(key)
        if tag is None:
            while True:
                self._seq[category] = self._seq.get(category, 0) + 1
                candidate = f"[{category}_{self._seq[category]}]"
                if candidate not in self._reserved:
                    tag = candidate
                    break
            self._by_val[key], self.to_raw[tag] = tag, raw
        self.counts[category] = self.counts.get(category, 0) + 1
        self.total += 1
        return tag


def _is_surname(word: str) -> bool:
    return any(SURNAME_RE.search(part) is not None for part in word.split("-"))


def _is_upper_name_token(word: str) -> bool:
    low = word.lower()
    if (
        low in NON_NAME_WORDS
        or low in UPPER_NON_NAME_WORDS
        or low in LOWER_PATR_STOP_WORDS
        or low.endswith(UPPER_ADJ_SUFFIXES)
    ):
        return False
    return all(HAS_CYR_VOWEL_RE.search(part) is not None for part in word.split("-"))


def _is_upper_surname(word: str) -> bool:
    if not _is_upper_name_token(word):
        return False
    return any(UPPER_SURNAME_RE.search(part) is not None for part in word.split("-"))


def _expand_yo(stem: str) -> str:
    return "".join("[её]" if c in "её" else re.escape(c) for c in stem)


def _known_name_patterns(known_names: Collection[str]) -> list[re.Pattern[str]]:
    tokens = {
        p
        for raw in known_names
        for p in (raw.strip(), *re.split(r"[\s\-]+", raw.strip()))
        if len(p) >= 2
        and p.lower() not in NON_NAME_WORDS
        and p.lower() not in LOWER_PATR_STOP_WORDS
    }
    patterns: list[re.Pattern[str]] = []
    for tok in sorted(tokens, key=len, reverse=True):
        if CYR_WORD_RE.fullmatch(tok):
            low = tok.lower()
            norm = low.replace("ё", "е")
            if len(low) == 2:
                body = _expand_yo(low)
            elif len(low) >= 5 and low.endswith(("ий", "ый", "ой", "ая", "яя")):
                stem, tail = low[:-2], ADJ_NAME_ENDINGS
                base = _expand_yo(stem) + tail
                fleeting = FLEETING_VOWEL_STEMS.get(norm)
                body = (
                    f"(?:{base}|{'|'.join(f'{_expand_yo(alt)}[{CL}]{{1,2}}' for alt in fleeting)})"
                    if fleeting
                    else base
                )
            elif len(low) == 3 and low[-1] in "аяоеиыуэюьй":
                stem, tail = low[:-1], f"[{CL}]{{1,2}}"
                base = _expand_yo(stem) + tail
                fleeting = FLEETING_VOWEL_STEMS.get(norm)
                body = (
                    f"(?:{base}|{'|'.join(f'{_expand_yo(alt)}[{CL}]{{1,2}}' for alt in fleeting)})"
                    if fleeting
                    else base
                )
            elif len(low) >= 4 and low[-1] in "аяоеиыуэюьй":
                stem, tail = low[:-1], f"[{CL}]{{0,3}}"
                base = _expand_yo(stem) + tail
                fleeting = FLEETING_VOWEL_STEMS.get(norm)
                body = (
                    f"(?:{base}|{'|'.join(f'{_expand_yo(alt)}[{CL}]{{1,2}}' for alt in fleeting)})"
                    if fleeting
                    else base
                )
            else:
                stem, tail = low, f"[{CL}]{{0,2}}"
                base = _expand_yo(stem) + tail
                fleeting = FLEETING_VOWEL_STEMS.get(norm)
                body = (
                    f"(?:{base}|{'|'.join(f'{_expand_yo(alt)}[{CL}]{{1,2}}' for alt in fleeting)})"
                    if fleeting
                    else base
                )
        else:
            body = re.escape(tok)
        patterns.append(re.compile(rf"(?<![{CA}A-Za-z0-9_]){body}(?![{CA}A-Za-z0-9_])", re.I))
    return patterns


def _replace_person_patterns(text: str, book: _PlaceholderBook) -> str:
    def _sub_lower_snp(m: re.Match[str]) -> str:
        w1, w2, w3 = m.group(1), m.group(2), m.group(3)
        if (
            w3 in NON_PATRONYMIC_WORDS
            or w1 in NON_NAME_WORDS
            or w1 in LOWER_PATR_STOP_WORDS
            or w2 in NON_NAME_WORDS
            or w2 in LOWER_PATR_STOP_WORDS
        ):
            return m.group(0)
        if _is_surname(w1) or not NEXT_CYR_RE.match(m.string[m.end() :]):
            return book.tag("PERSON", m.group(0))
        return m.group(0)

    def _sub_lower_nps(m: re.Match[str]) -> str:
        w1, w2, w3 = m.group(1), m.group(2), m.group(3)
        if w2 in NON_PATRONYMIC_WORDS or w1 in NON_NAME_WORDS or w1 in LOWER_PATR_STOP_WORDS:
            return m.group(0)
        if (
            w3 not in NON_NAME_WORDS
            and w3 not in LOWER_PATR_STOP_WORDS
            and (_is_surname(w3) or len(w3) <= 4 or not NEXT_CYR_RE.match(m.string[m.end() :]))
        ):
            return book.tag("PERSON", m.group(0))
        return f"{book.tag('PERSON', f'{w1} {w2}')} {w3}"

    def _sub_lower_patr(m: re.Match[str]) -> str:
        w1, w2 = m.group(1), m.group(2)
        if w2 in NON_PATRONYMIC_WORDS or w1 in NON_NAME_WORDS or w1 in LOWER_PATR_STOP_WORDS:
            return m.group(0)
        return book.tag("PERSON", m.group(0))

    def _sub_cap(m: re.Match[str]) -> str:
        ws = [w for w in m.groups() if w is not None]
        if len(ws) == 3:
            if ws[1].lower() in NON_NAME_WORDS or ws[2].lower() in NON_NAME_WORDS:
                return m.group(0)
            if ws[0].lower() not in NON_NAME_WORDS and (_is_surname(ws[0]) or _is_surname(ws[2])):
                return book.tag("PERSON", m.group(0))
            if _is_surname(ws[1]) or (ws[0].lower() in NON_NAME_WORDS and _is_surname(ws[2])):
                return f"{ws[0]} {book.tag('PERSON', f'{ws[1]} {ws[2]}')}"
            return m.group(0)
        if any(w.lower() in NON_NAME_WORDS for w in ws):
            return m.group(0)
        return (
            book.tag("PERSON", m.group(0))
            if (_is_surname(ws[0]) or _is_surname(ws[-1]))
            else m.group(0)
        )

    def _sub_patr(m: re.Match[str]) -> str:
        w1, w2 = m.group(1), m.group(2)
        if w2.lower() in NON_PATRONYMIC_WORDS:
            return m.group(0)
        return (
            f"{w1} {book.tag('PERSON', w2)}"
            if w1.lower() in NON_NAME_WORDS
            else book.tag("PERSON", m.group(0))
        )

    def _sub_upper(m: re.Match[str]) -> str:
        w1, w2 = m.group(1), m.group(2)
        if not (_is_upper_name_token(w1) and _is_upper_name_token(w2)):
            return m.group(0)
        if _is_upper_surname(w1) or _is_upper_surname(w2):
            return book.tag("PERSON", m.group(0))
        return m.group(0)

    def _sub_intro(m: re.Match[str]) -> str:
        prefix, raw_span = m.group(1), m.group(2)
        end_pos = 0
        kept: list[str] = []
        for tok_m in re.finditer(r"\S+", raw_span):
            tok = tok_m.group(0)
            low = tok.lower()
            if low in NON_NAME_WORDS or (tok.isupper() and not _is_upper_name_token(tok)):
                break
            kept.append(tok)
            end_pos = tok_m.end()
        if end_pos == 0:
            return m.group(0)
        prefix_word = prefix.strip().rstrip(":").strip()
        if (
            prefix_word.isupper()
            and all(tok.isupper() for tok in kept)
            and "зовут" not in prefix_word.lower()
            and not any(_is_upper_surname(tok) for tok in kept)
        ):
            return m.group(0)
        return f"{prefix}{book.tag('PERSON', raw_span[:end_pos])}{raw_span[end_pos:]}"

    text = DIRECT_PERSON_RE.sub(lambda m: book.tag("PERSON", m.group(0)), text)
    text = LOWER_FIO_SNP_RE.sub(_sub_lower_snp, text)
    text = LOWER_FIO_NPS_RE.sub(_sub_lower_nps, text)
    text = LOWER_TWO_PATR_RE.sub(_sub_lower_patr, text)
    text = TWO_PATR_RE.sub(_sub_patr, text)
    text = MULTI_CAP_RE.sub(_sub_cap, text)
    text = MULTI_UPPER_RE.sub(_sub_upper, text)
    return INTRO_NAME_RE.sub(_sub_intro, text)


def _block(message: str, reason: str) -> None:
    logger.warning("deidentification_gate_blocked", reason=reason)
    raise GateBlockedError(message, details={"reason": reason})


def _strip_generated_tags(text: str, generated_tags: frozenset[str]) -> str:
    if not generated_tags:
        return text
    return TAG_RE.sub(lambda m: "" if m.group(0) in generated_tags else m.group(0), text)


def _match_satisfied_tag(tail: str, generated_tags: frozenset[str]) -> re.Match[str] | None:
    m_sat = SAT_TAG_RE.match(tail)
    if m_sat is not None and m_sat.group("tag") in generated_tags:
        return m_sat
    return None


def _match_pre_satisfied_tag(head: str, generated_tags: frozenset[str]) -> re.Match[str] | None:
    m_pre = PRE_SAT_TAG_RE.search(head)
    if m_pre is not None and m_pre.group("tag") in generated_tags:
        return m_pre
    return None


def _has_suspicious_tokens(fragment: str) -> bool:
    return (
        any(c.isdigit() for c in fragment)
        or CAP_WORD_RE.search(fragment) is not None
        or UPPER_LAT_RE.search(fragment) is not None
        or UPPER_CYR_RE.search(fragment) is not None
    )


def _first_tail_clause(tail: str, generated_tags: frozenset[str]) -> str:
    stripped = _strip_generated_tags(tail, generated_tags).lstrip(" \t\u00a0:\r\n")
    return re.split(r"[.!?\n]", stripped)[0]


def _assert_no_residual_pii(
    sanitized_text: str,
    *,
    known_names: Collection[str],
    generated_tags: frozenset[str] = frozenset(),
) -> None:
    probe = _strip_generated_tags(sanitized_text, generated_tags)
    if RES_DIGITS_RE.search(probe):
        _block("Residual numeric identifier detected.", "residual_digit_run")
    if "@" in probe:
        _block("Residual handle or email marker detected.", "residual_at_sign")
    for m in RES_DOC_RE.finditer(sanitized_text):
        head = sanitized_text[max(0, m.start() - 25) : m.start()]
        head_clause = re.split(r"[.!?\n]", _strip_generated_tags(head, generated_tags))[-1]
        if any(c.isdigit() for c in head_clause):
            _block("Residual document context detected.", "residual_doc_marker")
        tail = sanitized_text[m.end() : m.end() + 30]
        m_sat = _match_satisfied_tag(tail, generated_tags)
        if m_sat is None:
            clean = _first_tail_clause(tail, generated_tags)
            if _has_suspicious_tokens(clean):
                _block("Residual document context detected.", "residual_doc_marker")
        else:
            after = re.split(
                r"[,.;:!?\n()]", _strip_generated_tags(tail[m_sat.end() :], generated_tags)
            )[0]
            if _has_suspicious_tokens(after):
                _block("Residual document context detected.", "residual_doc_marker")
    for m in RES_SERIES_RE.finditer(sanitized_text):
        head = sanitized_text[max(0, m.start() - 25) : m.start()]
        head_clause = re.split(r"[.!?\n]", _strip_generated_tags(head, generated_tags))[-1]
        if RES_SERIES_CUE_RE.search(head_clause) and any(c.isdigit() for c in head_clause):
            _block("Residual document context detected.", "residual_doc_marker")
        tail = sanitized_text[m.end() : m.end() + 30]
        m_sat = _match_satisfied_tag(tail, generated_tags)
        if m_sat is None:
            clean = _first_tail_clause(tail, generated_tags)
            if RES_SERIES_CUE_RE.search(f"{head_clause} {clean}") and _has_suspicious_tokens(clean):
                _block("Residual document context detected.", "residual_doc_marker")
        else:
            after = re.split(
                r"[,.;:!?\n()]", _strip_generated_tags(tail[m_sat.end() :], generated_tags)
            )[0]
            if RES_SERIES_CUE_RE.search(after) and _has_suspicious_tokens(after):
                _block("Residual document context detected.", "residual_doc_marker")
    for m in RES_ID_RE.finditer(sanitized_text):
        head = sanitized_text[max(0, m.start() - 25) : m.start()]
        is_post_birth = POST_BIRTH_MARKER_RE.fullmatch(m.group(0)) is not None
        if is_post_birth and _match_pre_satisfied_tag(head, generated_tags) is not None:
            continue
        if is_post_birth:
            head_clause = re.split(r"[.!?\n]", _strip_generated_tags(head, generated_tags))[-1]
            if any(c.isdigit() for c in head_clause):
                _block("Residual personal marker detected.", "residual_identity_marker")
        tail = sanitized_text[m.end() : m.end() + 35]
        m_sat = _match_satisfied_tag(tail, generated_tags)
        if m_sat is None:
            clean = _first_tail_clause(tail, generated_tags)
            if RES_TOK_RE.search(clean):
                _block("Residual personal marker detected.", "residual_identity_marker")
        else:
            after = re.split(
                r"[,.;:!?\n()]", _strip_generated_tags(tail[m_sat.end() :], generated_tags)
            )[0]
            first_word = after.strip().split()[0] if after.strip() else ""
            if _has_suspicious_tokens(after) or (first_word and _is_surname(first_word)):
                _block("Residual personal marker detected.", "residual_identity_marker")
    for pat in _known_name_patterns(known_names):
        if pat.search(probe):
            _block("Known personal name survived redaction.", "residual_known_name")


def reassemble(text: str, placeholder_map: Mapping[str, str]) -> str:
    """Однопроходная обратная подстановка меток в оперативной памяти."""
    if not placeholder_map:
        return text
    keys = "|".join(re.escape(k) for k in sorted(placeholder_map, key=len, reverse=True))
    return re.compile(keys).sub(lambda m: placeholder_map[m.group(0)], text)


def compute_plan_day(event_at: datetime, plan_started_at: datetime) -> int:
    return max(1, (event_at.date() - plan_started_at.date()).days + 1)


_METRIC_KEY_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "systolic_bp": "систолическое АД",
        "diastolic_bp": "диастолическое АД",
        "pulse": "пульс",
        "heart_rate": "пульс",
        "body_temp": "температура тела",
        "temperature": "температура тела",
        "pain_0_10": "уровень боли",
        "pain": "уровень боли",
        "spo2": "сатурация",
        "weight": "вес",
        "glucose": "глюкоза",
        "blood_glucose": "глюкоза крови",
    }
)
_TRIAGE_LEVEL_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "ok": "норма",
        "watch": "наблюдение",
        "contact_doctor": "нужна связь с врачом",
        "urgent": "срочная помощь",
    }
)
_TRIAGE_TRIGGER_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "checkin": "опрос самочувствия",
        "button": "оценка визита",
        "metric": "дневник показателей",
        "free_text": "сообщение пациента",
    }
)
_TRIAGE_REASON_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "red_flag": "тревожные симптомы",
        "rule_match": "отклонение по правилам протокола",
        "default": "плановая оценка",
        "default_ok": "без отклонений",
        "insufficient_data": "недостаточно данных",
        "engine_error": "требуется проверка врачом",
        "elevated_bp": "повышенное давление",
        "high_temp": "повышенная температура",
        "moderate_pain": "умеренная боль",
        "severe_pain": "выраженная боль",
        "miss_streak": "серия пропусков",
        "low_rate": "низкая приверженность",
        "stop_topic": "вопрос о схеме лечения",
    }
)
_HAS_CYR_RE: re.Pattern[str] = re.compile(rf"[{CA}]")


def _localize_code(raw: str, labels: Mapping[str, str], default: str) -> str:
    cleaned = raw.strip()
    mapped = labels.get(cleaned.lower())
    if mapped is not None:
        return mapped
    if cleaned and _HAS_CYR_RE.search(cleaned):
        return cleaned
    return default


def _format_metric_name(metric: RelativeDayMetric) -> str:
    if metric.title and metric.title.strip():
        return metric.title.strip()
    return _localize_code(metric.metric_key, _METRIC_KEY_LABELS, "показатель")


def _decline_ball(value: float) -> str:
    if not value.is_integer():
        return "балла"
    n = abs(int(value))
    if 11 <= (n % 100) <= 14:
        return "баллов"
    last = n % 10
    if last == 1:
        return "балл"
    if last in (2, 3, 4):
        return "балла"
    return "баллов"


def _format_metric_unit(value: float, unit: str) -> str:
    cleaned = unit.strip()
    if cleaned in ("C", "°C"):
        return "°C"
    if cleaned.lower() in ("баллы", "балл", "балла", "баллов", "points", "score"):
        return _decline_ball(value)
    return cleaned


def build_relative_day_context(
    *,
    now: datetime,
    plan_started_at: datetime,
    period_days: int,
    plan_item_titles: Collection[str],
    taken: int,
    skipped: int,
    missed: int,
    adherence_rate: float | None,
    open_escalations: int,
    open_consultations: int,
    metrics: Collection[tuple[datetime, str, float, str] | tuple[datetime, str, float, str, str]],
    triage_events: Collection[tuple[datetime, str, str, str]],
    recent_checkins_count: int,
) -> RelativeDayContext:
    """Строит обезличенный контекст наблюдения по относительным дням плана."""
    d = compute_plan_day
    metric_items = tuple(
        RelativeDayMetric(
            d(row[0], plan_started_at),
            row[1],
            row[2],
            row[3],
            row[4].strip() if len(row) == 5 and row[4].strip() else None,
        )
        for row in metrics
    )
    return RelativeDayContext(
        d(now, plan_started_at),
        period_days,
        tuple(t.strip() for t in plan_item_titles if t.strip()),
        taken,
        skipped,
        missed,
        round(adherence_rate * 100) if adherence_rate is not None else None,
        open_escalations,
        open_consultations,
        metric_items,
        tuple(RelativeDayTriage(d(t, plan_started_at), g, lv, r) for t, g, lv, r in triage_events),
        recent_checkins_count,
    )


def render_relative_day_context(ctx: RelativeDayContext) -> str:
    """Форматирует обезличенный контекст наблюдения без дат, имён и идентификаторов."""
    pct = f"{ctx.adherence_percent}%" if ctx.adherence_percent is not None else "нет данных"
    items = ", ".join(ctx.plan_item_titles) if ctx.plan_item_titles else "не указаны"
    lines = [
        f"День {ctx.plan_day} плана (период наблюдения: {ctx.period_days} дн.).",
        f"Пункты плана: {items}.",
        f"Приверженность: выполнено {ctx.taken}, пропущено {ctx.skipped}, "
        f"не выполнено {ctx.missed} (доля выполнения: {pct}).",
        f"Открытые эскалации: {ctx.open_escalations}, открытые консультации: "
        f"{ctx.open_consultations}, опросов за период: {ctx.recent_checkins_count}.",
    ]
    if ctx.recent_metrics:
        ms = "; ".join(
            f"День {m.plan_day} плана: {_format_metric_name(m)} "
            f"{int(m.value) if m.value.is_integer() else f'{m.value:g}'} "
            f"{_format_metric_unit(m.value, m.unit)}".strip()
            for m in ctx.recent_metrics
        )
        lines.append(f"Недавние показатели: {ms}.")
    if ctx.recent_triage:
        ts = "; ".join(
            f"День {t.plan_day} плана: уровень "
            f"«{_localize_code(t.level, _TRIAGE_LEVEL_LABELS, 'требуется оценка')}» "
            f"({_localize_code(t.trigger, _TRIAGE_TRIGGER_LABELS, 'событие наблюдения')}, "
            f"{_localize_code(t.reason, _TRIAGE_REASON_LABELS, 'по данным наблюдения')})"
            for t in ctx.recent_triage
        )
        lines.append(f"События оценки состояния: {ts}.")
    return "\n".join(lines)


def render_deterministic_summary(ctx: RelativeDayContext) -> str:
    return "Сводка по данным наблюдения (шаблон, без ИИ):\n" + render_relative_day_context(ctx)


def extract_context_allowed_numbers(ctx: RelativeDayContext) -> tuple[int | float, ...]:
    base: list[int | float] = [
        ctx.plan_day,
        ctx.period_days,
        ctx.taken,
        ctx.skipped,
        ctx.missed,
        ctx.open_escalations,
        ctx.open_consultations,
        ctx.recent_checkins_count,
    ]
    if ctx.adherence_percent is not None:
        base.append(ctx.adherence_percent)
    return (
        *base,
        *(v for m in ctx.recent_metrics for v in (m.plan_day, m.value)),
        *(t.plan_day for t in ctx.recent_triage),
    )


class DeidentificationGate:
    """Шлюз обезличивания: единственная точка сборки LlmRequest и вызова LlmPort."""

    def sanitize(self, text: str, *, known_names: Collection[str] = ()) -> DeidentifiedPayload:
        preexisting_tags = frozenset(TAG_RE.findall(text))
        book, out = _PlaceholderBook(reserved_tags=preexisting_tags), text

        def _apply(category: str, pattern: re.Pattern[str], source: str) -> str:
            return pattern.sub(lambda m: book.tag(category, m.group(0)), source)

        for cat, pat in CATEGORY_RULES:
            out = _apply(cat, pat, out)
        out = BIRTH_DATE_CUE_RE.sub(
            lambda m: m.group(0)[: m.start(1) - m.start()] + book.tag("DATE", m.group(1)), out
        )
        out = BIRTH_DATE_POST_RE.sub(lambda m: book.tag("DATE", m.group(1)), out)
        out = CITY_CUE_RE.sub(
            lambda m: m.group(0)[: m.start(1) - m.start()] + book.tag("ADDRESS", m.group(1)), out
        )
        out = _replace_person_patterns(out, book)
        for pat in _known_name_patterns(known_names):
            out = _apply("PERSON", pat, out)
        _assert_no_residual_pii(
            out,
            known_names=known_names,
            generated_tags=frozenset(book.to_raw.keys()),
        )
        return DeidentifiedPayload(
            out,
            MappingProxyType(dict(book.to_raw)),
            book.total,
            MappingProxyType(dict(book.counts)),
        )

    def reassemble(self, text: str, placeholder_map: Mapping[str, str]) -> str:
        return reassemble(text, placeholder_map)

    def build_request(
        self,
        *,
        role: LlmRole,
        prompt_version: str,
        system_prompt: str,
        user_text: str,
        known_names: Collection[str] = (),
        max_tokens: int = 512,
        temperature: float = 0.2,
    ) -> tuple[LlmRequest, DeidentifiedPayload]:
        payload = self.sanitize(user_text, known_names=known_names)
        req = LlmRequest(
            role, prompt_version, system_prompt, payload.sanitized_text, max_tokens, temperature
        )
        return req, payload

    async def invoke(
        self,
        llm_port: LlmPort,
        *,
        role: LlmRole,
        prompt_version: str,
        system_prompt: str,
        user_text: str,
        known_names: Collection[str] = (),
        max_tokens: int = 512,
        temperature: float = 0.2,
        timeout_seconds: float = 15.0,
    ) -> GateInvocationResult:
        req, payload = self.build_request(
            role=role,
            prompt_version=prompt_version,
            system_prompt=system_prompt,
            user_text=user_text,
            known_names=known_names,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        try:
            response = await asyncio.wait_for(llm_port.generate(req), timeout=timeout_seconds)
        except TimeoutError:
            raise LlmTimeoutError("LLM request timed out.") from None
        return GateInvocationResult(response=response, payload=payload)


__all__ = [
    "DeidentificationGate",
    "DeidentifiedPayload",
    "GateBlockedError",
    "GateInvocationResult",
    "RelativeDayContext",
    "RelativeDayMetric",
    "RelativeDayTriage",
    "build_relative_day_context",
    "compute_plan_day",
    "extract_context_allowed_numbers",
    "reassemble",
    "render_deterministic_summary",
    "render_relative_day_context",
]
