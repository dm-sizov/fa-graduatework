from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from application.ports.llm import LlmRole
from domain.errors import ValidationError
from infrastructure.logging import get_logger

logger = get_logger(__name__)

DEFAULT_PROMPTS_DIR: Path = Path(__file__).resolve().parents[3] / "prompts"

L2_FAQ_PROMPT_VERSION: str = "l2_faq_v1"
L3_DRAFT_PROMPT_VERSION: str = "l3_draft_v1"
L4_SUMMARY_PROMPT_VERSION: str = "l4_summary_v1"

_PROMPT_ROLE_MAP: Mapping[str, LlmRole] = {
    L2_FAQ_PROMPT_VERSION: "L2_faq",
    L3_DRAFT_PROMPT_VERSION: "L3_draft",
    L4_SUMMARY_PROMPT_VERSION: "L4_summary",
}
ALLOWED_PROMPT_VERSIONS: frozenset[str] = frozenset(_PROMPT_ROLE_MAP.keys())
_VERSION_SLUG_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_]+$")


@dataclass(frozen=True, slots=True)
class PromptTemplate:
    """Версионированный системный промпт вспомогательной роли LLM."""

    version: str
    role: LlmRole
    system_prompt: str


def load_prompt(version: str, *, prompts_dir: Path | None = None) -> PromptTemplate:
    """Загружает разрешённый шаблон промпта из каталога prompts с проверкой имени."""
    if not _VERSION_SLUG_RE.fullmatch(version) or version not in _PROMPT_ROLE_MAP:
        logger.warning("prompt_load_rejected", prompt_version=version, reason="unknown_version")
        raise ValidationError(f"Unknown prompt version: '{version}'.", code="PROMPT_LOAD_ERROR")

    base_dir = (prompts_dir if prompts_dir is not None else DEFAULT_PROMPTS_DIR).resolve()
    target = (base_dir / f"{version}.txt").resolve()
    if not target.is_relative_to(base_dir):
        logger.warning("prompt_load_rejected", prompt_version=version, reason="path_traversal")
        raise ValidationError("Prompt path escapes prompts directory.", code="PROMPT_LOAD_ERROR")

    try:
        content = target.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        logger.warning("prompt_load_rejected", prompt_version=version, reason="read_error")
        raise ValidationError("Failed to read prompt template.", code="PROMPT_LOAD_ERROR") from None

    if not content:
        logger.warning("prompt_load_rejected", prompt_version=version, reason="empty_template")
        raise ValidationError("Prompt template is empty.", code="PROMPT_LOAD_ERROR")

    return PromptTemplate(version=version, role=_PROMPT_ROLE_MAP[version], system_prompt=content)


__all__ = [
    "ALLOWED_PROMPT_VERSIONS",
    "DEFAULT_PROMPTS_DIR",
    "L2_FAQ_PROMPT_VERSION",
    "L3_DRAFT_PROMPT_VERSION",
    "L4_SUMMARY_PROMPT_VERSION",
    "PromptTemplate",
    "load_prompt",
]
