from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from domain.errors import ValidationError
from domain.protocol.schema import EducationalCardSpec, FaqItemSpec
from domain.triage.red_flags import _phrase_matches, normalize_ru_text


@dataclass(frozen=True, slots=True)
class FaqMatchResult:
    matched: bool
    kind: Literal["faq", "educational_card"] | None
    key: str | None
    title: str | None
    body: str | None
    score: float


_RU_STOPWORDS: frozenset[str] = frozenset(
    {
        "что",
        "как",
        "для",
        "или",
        "при",
        "если",
        "это",
        "про",
        "под",
        "над",
        "без",
        "его",
        "ее",
        "их",
        "мне",
        "меня",
        "мой",
        "моя",
        "мое",
        "вас",
        "вам",
        "тут",
        "там",
        "вот",
        "уже",
        "еще",
    }
)

_RU_SUFFIXES: tuple[str, ...] = (
    "иями",
    "ями",
    "ами",
    "ого",
    "его",
    "ому",
    "ему",
    "ыми",
    "ими",
    "ать",
    "ять",
    "ить",
    "еть",
    "уть",
    "ешь",
    "ишь",
    "ете",
    "ите",
    "ала",
    "али",
    "ила",
    "или",
    "ил",
    "ал",
    "ой",
    "ей",
    "ий",
    "ый",
    "ая",
    "яя",
    "ое",
    "ее",
    "ые",
    "ие",
    "ов",
    "ев",
    "ом",
    "ем",
    "ам",
    "ям",
    "ах",
    "ях",
    "ую",
    "юю",
    "ть",
    "ся",
    "сь",
    "а",
    "я",
    "у",
    "ю",
    "о",
    "е",
    "ы",
    "и",
    "ь",
)


def _stem_ru(token: str) -> str:
    if len(token) < 5:
        return token
    for suffix in _RU_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: len(token) - len(suffix)]
    return token


def _tokenize_stems(text: str) -> frozenset[str]:
    tokens = normalize_ru_text(text).split()
    return frozenset(_stem_ru(tok) for tok in tokens if len(tok) >= 3 and tok not in _RU_STOPWORDS)


def _tokens_similar(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)):
        return min(len(a), len(b)) >= max(len(a), len(b)) - 2
    return False


def _score_phrase(
    norm_query: str,
    query_stems: frozenset[str],
    phrase: str,
    *,
    weight: float,
    allow_exact: bool,
) -> float:
    norm_phrase = normalize_ru_text(phrase)
    if not norm_phrase:
        return 0.0
    if allow_exact and _phrase_matches(norm_query, norm_phrase):
        return 1.0
    phrase_stems = _tokenize_stems(phrase)
    if not phrase_stems or not query_stems:
        return 0.0
    matched_in_p = sum(
        1 for p_tok in phrase_stems if any(_tokens_similar(p_tok, q_tok) for q_tok in query_stems)
    )
    if matched_in_p == 0:
        return 0.0
    union_len = len(phrase_stems | query_stems)
    raw = weight * (matched_in_p / len(phrase_stems) + 0.1 * (matched_in_p / union_len))
    return min(0.99, raw)


def _score_candidate(
    norm_query: str,
    query_stems: frozenset[str],
    *,
    keywords: Sequence[str],
    title: str,
) -> float:
    best = 0.0
    for kw in keywords:
        score = _score_phrase(norm_query, query_stems, kw, weight=1.0, allow_exact=True)
        if score > best:
            best = score
            if best >= 1.0:
                return 1.0
    title_score = _score_phrase(norm_query, query_stems, title, weight=0.85, allow_exact=False)
    return max(best, title_score)


def match_faq(
    query: str,
    *,
    faq_items: Sequence[FaqItemSpec],
    educational_cards: Sequence[EducationalCardSpec] = (),
    min_score: float = 0.5,
) -> FaqMatchResult:
    if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
        raise ValidationError("min_score must be a finite number in (0.0, 1.0].")
    try:
        min_score_f = float(min_score)
    except OverflowError as exc:
        raise ValidationError("min_score must be a finite number in (0.0, 1.0].") from exc
    if not math.isfinite(min_score_f) or min_score_f <= 0.0 or min_score_f > 1.0:
        raise ValidationError("min_score must be a finite number in (0.0, 1.0].")

    norm_query = normalize_ru_text(query)
    if not norm_query or (not faq_items and not educational_cards):
        return FaqMatchResult(
            matched=False,
            kind=None,
            key=None,
            title=None,
            body=None,
            score=0.0,
        )

    query_stems = _tokenize_stems(query)
    candidates: list[tuple[float, int, str, Literal["faq", "educational_card"], str, str]] = []

    for faq in faq_items:
        score = _score_candidate(
            norm_query,
            query_stems,
            keywords=faq.keywords,
            title=faq.title,
        )
        candidates.append((score, 0, faq.key, "faq", faq.title, faq.answer))

    for card in educational_cards:
        score = _score_candidate(
            norm_query,
            query_stems,
            keywords=card.keywords,
            title=card.title,
        )
        candidates.append((score, 1, card.key, "educational_card", card.title, card.body))

    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    best_score, _, best_key, best_kind, best_title, best_body = candidates[0]

    if best_score >= min_score_f:
        return FaqMatchResult(
            matched=True,
            kind=best_kind,
            key=best_key,
            title=best_title,
            body=best_body,
            score=best_score,
        )
    return FaqMatchResult(
        matched=False,
        kind=None,
        key=None,
        title=None,
        body=None,
        score=best_score,
    )


__all__ = [
    "FaqMatchResult",
    "match_faq",
]
