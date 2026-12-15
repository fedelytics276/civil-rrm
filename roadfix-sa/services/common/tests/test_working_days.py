"""Unit tests for the South African working-day calendar."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from roadfix_common.clock import SAST
from roadfix_common.working_days import (
    WorkingDayCalendar,
    easter_sunday,
    statutory_public_holidays,
)


@pytest.mark.parametrize(
    ("year", "expected"),
    [
        (2008, date(2008, 3, 23)),
        (2011, date(2011, 4, 24)),
        (2019, date(2019, 4, 21)),
        (2024, date(2024, 3, 31)),
        (2025, date(2025, 4, 20)),
        (2038, date(2038, 4, 25)),
    ],
)
def test_easter_sunday(year: int, expected: date) -> None:
    assert easter_sunday(year) == expected


def test_2025_statutory_holidays_include_easter_based_days() -> None:
    holidays = statutory_public_holidays(2025)
    assert holidays[date(2025, 4, 18)] == "Good Friday"
    assert holidays[date(2025, 4, 21)] == "Family Day"
    # Freedom Day, 27 April 2025, fell on a Sunday, so Monday 28 April was also a holiday.
    assert holidays[date(2025, 4, 28)] == "Freedom Day (observed)"
    assert len(holidays) == 13


@pytest.mark.parametrize(
    ("sunday", "monday"),
    [
        (date(2023, 1, 1), date(2023, 1, 2)),  # New Year's Day
        (date(2023, 9, 24), date(2023, 9, 25)),  # Heritage Day
        (date(2024, 6, 16), date(2024, 6, 17)),  # Youth Day
        (date(2027, 3, 21), date(2027, 3, 22)),  # Human Rights Day
    ],
)
def test_sunday_holiday_makes_following_monday_a_holiday(sunday: date, monday: date) -> None:
    calendar = WorkingDayCalendar()
    assert calendar.is_public_holiday(sunday)
    assert calendar.is_public_holiday(monday)
    assert not calendar.is_working_day(monday)


def test_christmas_on_sunday_adds_no_tuesday_without_a_declaration() -> None:
    # Act 36 of 1994 s2(1) only moves to Monday, which is already Day of Goodwill.
    # 27 December 2022 was a holiday only because it was declared under s2A.
    assert date(2022, 12, 27) not in statutory_public_holidays(2022)
    assert WorkingDayCalendar().is_public_holiday(date(2022, 12, 27))
    assert WorkingDayCalendar(declared_holidays={}).is_working_day(date(2022, 12, 27))


def test_2024_public_holidays_include_sunday_substitute_and_election_day() -> None:
    holidays = WorkingDayCalendar().public_holidays(2024)
    assert len(holidays) == 14
    assert date(2024, 6, 17) in holidays
    assert date(2024, 5, 29) in holidays


def test_weekends_are_not_working_days() -> None:
    calendar = WorkingDayCalendar()
    assert not calendar.is_working_day(date(2025, 6, 7))  # Saturday
    assert not calendar.is_working_day(date(2025, 6, 8))  # Sunday
    assert calendar.is_working_day(date(2025, 6, 9))  # Monday


def test_add_working_days_skips_weekends_and_holidays() -> None:
    calendar = WorkingDayCalendar()
    assert calendar.add_working_days(date(2025, 6, 6), 0) == date(2025, 6, 6)
    assert calendar.add_working_days(date(2025, 6, 6), 1) == date(2025, 6, 9)
    # Requirement 11.6: 10 working days after a Work_Order closed on Monday 15 December 2025,
    # across Day of Reconciliation, Christmas, Day of Goodwill and New Year's Day.
    assert calendar.add_working_days(date(2025, 12, 15), 10) == date(2026, 1, 2)
    with pytest.raises(ValueError):
        calendar.add_working_days(date(2025, 6, 6), -1)


def test_dispute_deadline_over_easter() -> None:
    # Requirement 6.10: dispute created Friday 11 April 2025 10:00 SAST; Good Friday and
    # Family Day are skipped, so it escalates on Tuesday 22 April 2025 at 10:00 SAST.
    created = datetime(2025, 4, 11, 10, 0, tzinfo=SAST)
    assert WorkingDayCalendar().working_day_deadline(created, 5) == datetime(2025, 4, 22, 10, 0, tzinfo=SAST)


def test_deadline_uses_the_sast_date_of_the_start() -> None:
    # 23:30 UTC on Friday is 01:30 SAST on Saturday, so counting starts from Saturday.
    created = datetime(2025, 4, 11, 23, 30, tzinfo=UTC)
    deadline = WorkingDayCalendar().working_day_deadline(created, 1)
    assert deadline == datetime(2025, 4, 14, 1, 30, tzinfo=SAST)
    assert deadline.utcoffset() == SAST.utcoffset(None)
