from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from domain.errors import ValidationError

DEFAULT_PAGE_LIMIT: int = 20
MAX_PAGE_LIMIT: int = 100
MAX_CURSOR_LEN: int = 256


@dataclass(frozen=True, slots=True)
class KeysetCursor:
    """Декодированный keyset-курсор для сортировки (created_at DESC, id DESC)."""

    created_at: datetime
    id: UUID


def validate_page_limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < 1 or limit > MAX_PAGE_LIMIT:
        raise ValidationError("limit must be an integer between 1 and 100.")
    return limit


def encode_keyset_cursor(created_at: datetime, item_id: UUID) -> str:
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValidationError("Cursor timestamp must be timezone-aware.")
    payload = {"i": str(item_id), "t": created_at.astimezone(UTC).isoformat()}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_keyset_cursor(raw_cursor: str) -> KeysetCursor:
    if not raw_cursor or len(raw_cursor) > MAX_CURSOR_LEN or not raw_cursor.isascii():
        raise ValidationError("Invalid pagination cursor.", code="INVALID_CURSOR")
    try:
        padded = raw_cursor + "=" * (-len(raw_cursor) % 4)
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        if base64.urlsafe_b64encode(raw_bytes).decode("ascii").rstrip("=") != raw_cursor:
            raise ValidationError("Invalid pagination cursor.", code="INVALID_CURSOR")
        data: object = json.loads(raw_bytes.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise ValidationError("Invalid pagination cursor.", code="INVALID_CURSOR") from exc

    if not isinstance(data, dict) or set(data.keys()) != {"i", "t"}:
        raise ValidationError("Invalid pagination cursor.", code="INVALID_CURSOR")
    raw_id = data["i"]
    raw_ts = data["t"]
    if not isinstance(raw_id, str) or not isinstance(raw_ts, str):
        raise ValidationError("Invalid pagination cursor.", code="INVALID_CURSOR")

    try:
        parsed_dt = datetime.fromisoformat(raw_ts)
        parsed_id = UUID(raw_id)
    except ValueError as exc:
        raise ValidationError("Invalid pagination cursor.", code="INVALID_CURSOR") from exc

    if parsed_dt.tzinfo is None or parsed_dt.utcoffset() is None:
        raise ValidationError("Invalid pagination cursor.", code="INVALID_CURSOR")
    try:
        utc_dt = parsed_dt.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValidationError("Invalid pagination cursor.", code="INVALID_CURSOR") from exc
    return KeysetCursor(created_at=utc_dt, id=parsed_id)


__all__ = [
    "DEFAULT_PAGE_LIMIT",
    "MAX_CURSOR_LEN",
    "MAX_PAGE_LIMIT",
    "KeysetCursor",
    "decode_keyset_cursor",
    "encode_keyset_cursor",
    "validate_page_limit",
]
