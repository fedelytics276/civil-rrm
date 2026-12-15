"""Unit tests for the SAST clock abstraction."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from roadfix_common.clock import SAST, ManualClock, SystemClock, to_sast, to_second


def test_sast_is_utc_plus_two() -> None:
    assert SAST.utcoffset(None) == timedelta(hours=2)
    assert to_sast(datetime(2025, 1, 1, 22, 30, tzinfo=UTC)) == datetime(2025, 1, 2, 0, 30, tzinfo=SAST)


def test_naive_datetime_is_refused() -> None:
    with pytest.raises(ValueError):
        to_sast(datetime(2025, 1, 1, 12, 0))
    with pytest.raises(ValueError):
        ManualClock(datetime(2025, 1, 1, 12, 0))


def test_to_second_truncates_microseconds() -> None:
    assert to_second(datetime(2025, 1, 1, 10, 0, 5, 999_999, tzinfo=SAST)) == datetime(
        2025, 1, 1, 10, 0, 5, tzinfo=SAST
    )


def test_system_clock_returns_aware_sast() -> None:
    now = SystemClock().now()
    assert now.utcoffset() == timedelta(hours=2)
    assert abs(now - datetime.now(UTC)) < timedelta(seconds=5)


def test_manual_clock_set_advance_and_today() -> None:
    clock = ManualClock(datetime(2025, 3, 31, 21, 59, 59, 500_000, tzinfo=UTC))
    assert clock.now() == datetime(2025, 3, 31, 23, 59, 59, 500_000, tzinfo=SAST)
    assert clock.now_to_second() == datetime(2025, 3, 31, 23, 59, 59, tzinfo=SAST)
    assert clock.today() == date(2025, 3, 31)

    clock.advance(timedelta(seconds=1))
    assert clock.today() == date(2025, 4, 1)

    with pytest.raises(ValueError):
        clock.advance(timedelta(seconds=-1))

    clock.set(datetime(2024, 1, 1, tzinfo=SAST))
    assert clock.now() == datetime(2024, 1, 1, tzinfo=SAST)
