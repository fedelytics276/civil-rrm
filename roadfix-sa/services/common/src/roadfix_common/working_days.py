"""South African working-day calendar.

A working day is a calendar day other than a Saturday, a Sunday or a South African public
holiday (glossary: Working day). It is used for ownership dispute escalation after
5 working days (Requirement 6.10) and the inspection-overdue check after 10 working days
(Requirement 11.6).

Public holidays follow the Public Holidays Act 36 of 1994:

* the 12 statutory holidays in the Schedule, including Good Friday and Family Day
  (Easter Monday), which move with Western Easter;
* section 2(1): whenever a public holiday falls on a Sunday, the following Monday is also
  a public holiday;
* section 2A: days the President declares as once-off public holidays. These cannot be
  computed, so the calendar takes them as data. :data:`DECLARED_PUBLIC_HOLIDAYS` holds the
  declarations published in the Government Gazette since 2016; add new declarations there
  or pass them to :class:`WorkingDayCalendar`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from functools import lru_cache
from types import MappingProxyType

from roadfix_common.clock import to_sast

_SATURDAY = 5
_SUNDAY = 6

# (month, day, name) of fixed-date statutory holidays in the Schedule to Act 36 of 1994.
_FIXED_HOLIDAYS: tuple[tuple[int, int, str], ...] = (
    (1, 1, "New Year's Day"),
    (3, 21, "Human Rights Day"),
    (4, 27, "Freedom Day"),
    (5, 1, "Workers' Day"),
    (6, 16, "Youth Day"),
    (8, 9, "National Women's Day"),
    (9, 24, "Heritage Day"),
    (12, 16, "Day of Reconciliation"),
    (12, 25, "Christmas Day"),
    (12, 26, "Day of Goodwill"),
)

# Once-off public holidays declared under section 2A of the Public Holidays Act.
DECLARED_PUBLIC_HOLIDAYS: Mapping[date, str] = MappingProxyType(
    {
        date(2016, 8, 3): "Local government elections",
        date(2016, 12, 27): "Public holiday declared (Christmas Day on a Sunday)",
        date(2019, 5, 8): "National and provincial elections",
        date(2021, 11, 1): "Local government elections",
        date(2022, 12, 27): "Public holiday declared (Christmas Day on a Sunday)",
        date(2023, 12, 15): "Public holiday declared (Rugby World Cup victory)",
        date(2024, 5, 29): "National and provincial elections",
    }
)


def easter_sunday(year: int) -> date:
    """Western (Gregorian) Easter Sunday, by the anonymous Gregorian algorithm."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741 - name from the published algorithm
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


@lru_cache(maxsize=256)
def statutory_public_holidays(year: int) -> Mapping[date, str]:
    """Statutory public holidays of ``year``, including Sunday→Monday substitutes."""
    easter = easter_sunday(year)
    named: list[tuple[date, str]] = [(date(year, m, d), name) for m, d, name in _FIXED_HOLIDAYS]
    named += [(easter - timedelta(days=2), "Good Friday"), (easter + timedelta(days=1), "Family Day")]

    holidays: dict[date, str] = {}
    for day, name in named:
        _add(holidays, day, name)
    for day, name in named:
        if day.weekday() == _SUNDAY:
            _add(holidays, day + timedelta(days=1), f"{name} (observed)")
    return MappingProxyType(holidays)


def _add(holidays: dict[date, str], day: date, name: str) -> None:
    holidays[day] = f"{holidays[day]}; {name}" if day in holidays else name


class WorkingDayCalendar:
    """South African working-day arithmetic over statutory and declared public holidays."""

    def __init__(self, declared_holidays: Mapping[date, str] = DECLARED_PUBLIC_HOLIDAYS) -> None:
        self._declared = dict(declared_holidays)

    def public_holidays(self, year: int) -> dict[date, str]:
        """All public holidays of ``year`` mapped to their names."""
        holidays = dict(statutory_public_holidays(year))
        for day, name in self._declared.items():
            if day.year == year:
                _add(holidays, day, name)
        return holidays

    def is_public_holiday(self, day: date) -> bool:
        return day in self._declared or day in statutory_public_holidays(day.year)

    def is_working_day(self, day: date) -> bool:
        return day.weekday() not in (_SATURDAY, _SUNDAY) and not self.is_public_holiday(day)

    def add_working_days(self, start: date, days: int) -> date:
        """Date of the ``days``-th working day after ``start`` (``start`` itself is not counted).

        ``days == 0`` returns ``start`` unchanged.
        """
        if days < 0:
            raise ValueError("days must be zero or positive")
        current = start
        remaining = days
        while remaining:
            current += timedelta(days=1)
            if self.is_working_day(current):
                remaining -= 1
        return current

    def working_day_deadline(self, start: datetime, days: int) -> datetime:
        """SAST moment ``days`` working days after ``start``.

        The deadline falls on :meth:`add_working_days` of ``start``'s SAST date, at the same
        SAST time of day as ``start``. A check is due once ``now >= deadline``; for example
        a dispute created on Friday 10:00 escalates 5 working days later, on the following
        Friday at 10:00 when no public holiday intervenes (Requirement 6.10).
        """
        start_sast = to_sast(start)
        deadline_day = self.add_working_days(start_sast.date(), days)
        return datetime.combine(deadline_day, start_sast.timetz())
