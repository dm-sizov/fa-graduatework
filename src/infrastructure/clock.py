from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Naive datetime is forbidden; pass a timezone-aware UTC datetime.")
    return value.astimezone(UTC)


class Clock(Protocol):
    """Порт UTC-времени (только timezone-aware datetime)."""

    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class MutableClock:
    def __init__(self, initial: datetime) -> None:
        self._current = _ensure_utc(initial)

    def now(self) -> datetime:
        return self._current

    def set(self, moment: datetime) -> None:
        self._current = _ensure_utc(moment)

    def advance(self, delta: timedelta) -> datetime:
        self._current = self._current + delta
        return self._current


class DemoOffsetClock:
    def __init__(self, offset: timedelta, base: Clock | None = None) -> None:
        self._offset = offset
        self._base: Clock = base if base is not None else SystemClock()

    def now(self) -> datetime:
        return _ensure_utc(self._base.now()) + self._offset


__all__ = [
    "Clock",
    "DemoOffsetClock",
    "MutableClock",
    "SystemClock",
]
