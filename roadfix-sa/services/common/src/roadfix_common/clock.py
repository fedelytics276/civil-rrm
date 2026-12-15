"""SAST clock abstraction.

Every service reads "now" through an injected :class:`Clock` so SLA, escalation, retention
and working-day logic can be tested with a controllable :class:`ManualClock`.

South African Standard Time is UTC+02:00 all year (no daylight saving), so it is modelled
as a fixed offset. That keeps services independent of the host's tz database.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta, timezone

SAST = timezone(timedelta(hours=2), "SAST")


def to_sast(moment: datetime) -> datetime:
    """Convert a timezone-aware datetime to SAST. Naive datetimes are refused."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("naive datetime has no timezone; pass a timezone-aware datetime")
    return moment.astimezone(SAST)


def to_second(moment: datetime) -> datetime:
    """Convert to SAST and drop sub-second precision (Audit_Log and Signal timestamps)."""
    return to_sast(moment).replace(microsecond=0)


class Clock(ABC):
    """Source of the current time, always returned as an aware SAST datetime."""

    @abstractmethod
    def now(self) -> datetime:
        """Current time in SAST."""

    def now_to_second(self) -> datetime:
        """Current SAST time truncated to the second."""
        return to_second(self.now())

    def today(self) -> date:
        """Current calendar date in SAST."""
        return self.now().date()


class SystemClock(Clock):
    """Wall-clock time from the host."""

    def now(self) -> datetime:
        return datetime.now(SAST)


class ManualClock(Clock):
    """Clock that only moves when told to; for tests and replays."""

    def __init__(self, start: datetime) -> None:
        self._now = to_sast(start)

    def now(self) -> datetime:
        return self._now

    def set(self, moment: datetime) -> None:
        self._now = to_sast(moment)

    def advance(self, delta: timedelta) -> datetime:
        """Move the clock forward by ``delta`` and return the new time."""
        if delta < timedelta(0):
            raise ValueError("a ManualClock cannot move backwards; use set() to rewind explicitly")
        self._now += delta
        return self._now
