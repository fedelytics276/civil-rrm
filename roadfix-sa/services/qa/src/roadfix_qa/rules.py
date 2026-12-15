"""Pure QA rules: inspection selection, Warranty_Period dates, overdue deadline, failure rate.

**Selection (11.1, Property 41).** Every repaired High and Critical Incident is selected. Each
Low and Medium repair is drawn separately: a Bernoulli trial with probability equal to the
inspection sample rate (0.00 % to 100.00 %, two decimals). :class:`RandomSampler` draws an
integer in ``[0, 10000)`` and selects when it is below the rate in hundredths of a percent, so
0 % never and 100 % always selects. The default source is :class:`random.SystemRandom`: a
Contractor cannot predict which repairs will be inspected. Tests inject a seeded
:class:`random.Random` for reproducible draws. An Incident without a Severity is inspected.

**Warranty_Period (11.2, 11.3, 11.7).** It starts on a SAST date and expires on the same day
of the month ``period_months`` later (clamped to the month's last day, as PostgreSQL date
arithmetic does). A repair is under warranty on ``day`` when ``starts_on <= day < expires_on``.

**Inspection overdue (11.6).** 10 working days after the Work_Order closure, at the closure's
SAST time of day, as :meth:`~roadfix_common.working_days.WorkingDayCalendar.working_day_deadline`.
"""

from __future__ import annotations

import calendar
import random
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol, runtime_checkable

from roadfix_common.domain import InspectionSelection, Severity
from roadfix_common.working_days import WorkingDayCalendar

INSPECTION_OVERDUE_WORKING_DAYS = 10
ALWAYS_INSPECTED: frozenset[Severity] = frozenset({Severity.HIGH, Severity.CRITICAL})
SAMPLE_SCALE = 10_000
"""Draws are integers below this; the rate is compared in hundredths of a percent."""
REPAIR_AUDIT_MILESTONES: tuple[int, ...] = (6, 12)
"""Months after the start of a Warranty_Period at which a drone repair audit may be selected (23.4)."""
_MIN_RATE = Decimal(0)
_MAX_RATE = Decimal(100)


@runtime_checkable
class InspectionSampler(Protocol):
    """One Bernoulli draw per Low or Medium repair."""

    def draw(self, rate_pct: Decimal) -> bool:
        """True with probability ``rate_pct`` / 100."""
        ...


def _threshold(rate_pct: Decimal) -> int:
    if not rate_pct.is_finite() or not _MIN_RATE <= rate_pct <= _MAX_RATE:
        raise ValueError(f"an inspection sample rate is 0% to 100%, not {rate_pct}%")
    return int((rate_pct * 100).to_integral_value(rounding=ROUND_HALF_UP))


class RandomSampler:
    """:class:`InspectionSampler` over a :class:`random.Random` (default: the OS source)."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng if rng is not None else random.SystemRandom()

    def draw(self, rate_pct: Decimal) -> bool:
        return self._rng.randrange(SAMPLE_SCALE) < _threshold(rate_pct)


def inspection_selection(
    severity: Severity | None, rate_pct: Decimal, sampler: InspectionSampler
) -> InspectionSelection | None:
    """Why the repair is inspected, or ``None`` when it is not selected (11.1)."""
    if severity is None:
        return InspectionSelection.SEVERITY_UNKNOWN
    if severity in ALWAYS_INSPECTED:
        return InspectionSelection.HIGH_OR_CRITICAL
    return InspectionSelection.SAMPLED if sampler.draw(rate_pct) else None


def add_months(day: date, months: int) -> date:
    """``day`` moved ``months`` calendar months on, clamped to the last day of the month."""
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def warranty_expires_on(starts_on: date, period_months: int) -> date:
    """The date a Warranty_Period started on ``starts_on`` expires (11.7)."""
    if not 1 <= period_months <= 60:
        raise ValueError(f"a Warranty_Period is 1 to 60 months, not {period_months}")
    return add_months(starts_on, period_months)


def under_warranty(starts_on: date, expires_on: date, day: date) -> bool:
    return starts_on <= day < expires_on


def inspection_due_at(closed_at: datetime, working_days: WorkingDayCalendar) -> datetime:
    """When a selected repair without a result becomes "inspection overdue" (11.6)."""
    return working_days.working_day_deadline(closed_at, INSPECTION_OVERDUE_WORKING_DAYS)


def failure_rate_pct(failed: int, repairs: int) -> Decimal | None:
    """``failed`` / ``repairs`` as a percentage to one decimal place (11.8); ``None`` with no repairs."""
    if repairs <= 0:
        return None
    return (Decimal(failed) * 100 / Decimal(repairs)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


__all__ = [
    "ALWAYS_INSPECTED",
    "INSPECTION_OVERDUE_WORKING_DAYS",
    "REPAIR_AUDIT_MILESTONES",
    "SAMPLE_SCALE",
    "InspectionSampler",
    "RandomSampler",
    "add_months",
    "failure_rate_pct",
    "inspection_due_at",
    "inspection_selection",
    "under_warranty",
    "warranty_expires_on",
]
