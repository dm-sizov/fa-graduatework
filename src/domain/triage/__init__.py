from __future__ import annotations

from domain.triage.engine import (
    DEFAULT_TRIAGE_MESSAGE_KEYS,
    TriageInputs,
    TriageResult,
    ValueBound,
    evaluate_triage,
)
from domain.triage.faq_matcher import (
    FaqMatchResult,
    match_faq,
)
from domain.triage.red_flags import (
    SYSTEM_RED_FLAG_CATALOG,
    SYSTEM_STOP_TOPIC_CATALOG,
    RedFlagMatch,
    StopTopicCategory,
    StopTopicMatch,
    detect_red_flags,
    detect_stop_topic,
    normalize_ru_text,
)

__all__ = [
    "DEFAULT_TRIAGE_MESSAGE_KEYS",
    "SYSTEM_RED_FLAG_CATALOG",
    "SYSTEM_STOP_TOPIC_CATALOG",
    "FaqMatchResult",
    "RedFlagMatch",
    "StopTopicCategory",
    "StopTopicMatch",
    "TriageInputs",
    "TriageResult",
    "ValueBound",
    "detect_red_flags",
    "detect_stop_topic",
    "evaluate_triage",
    "match_faq",
    "normalize_ru_text",
]
