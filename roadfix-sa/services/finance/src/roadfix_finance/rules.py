"""Pure Finance_Module rules: financial years, amounts, ratios and the 90% threshold (Requirement 12).

* Financial years (12.4): an Authority's financial year starts on the 1st of its start month,
  April (SANRAL, provincial roads departments) or July (municipalities and metro road
  agencies). A financial year is named by the calendar year it starts in: ``2026`` with an
  April start runs 1 April 2026 to 31 March 2027 and is shown as ``2026/27``.
* Amounts are :class:`~decimal.Decimal` Rand to the cent; nothing is converted to float.
  A Budget_Allocation is R0.01 to R999,999,999,999.99 (12.3).
* Ratios (12.5, 12.6) round half up: percentage used to 1 decimal place, cost per repair and
  cost per square metre to 2 decimal places. A zero divisor gives ``None``, shown as
  "not available".
* The 90% alert threshold (12.7) is compared exactly: ``spend * 10 > budget * 9``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from roadfix_common.domain import AuthorityType, DomainModel

APRIL = 4
JULY = 7
FINANCIAL_YEAR_START_MONTHS = (APRIL, JULY)
APRIL_START_TYPES = frozenset({AuthorityType.SANRAL, AuthorityType.PROVINCIAL_ROADS_DEPARTMENT})
MIN_FINANCIAL_YEAR = 2000
MAX_FINANCIAL_YEAR = 2100
MIN_BUDGET = Decimal("0.01")
MAX_BUDGET = Decimal("999999999999.99")
ALERT_THRESHOLD_PCT = Decimal(90)
NOT_AVAILABLE = "not available"
CENT = Decimal("0.01")
_TENTH = Decimal("0.1")
_ZERO = Decimal("0.00")


def default_start_month(authority_type: AuthorityType | str) -> int:
    """April for SANRAL and provincial roads departments, July for municipalities (12.4)."""
    return APRIL if AuthorityType(authority_type) in APRIL_START_TYPES else JULY


class FinancialYear(DomainModel):
    """One financial year of an Authority."""

    start_year: int
    """Calendar year the financial year starts in; the key used in storage and the API."""
    start_month: int
    starts_on: date
    ends_on: date
    """Last day of the financial year (inclusive)."""
    label: str
    """``2026/27``."""

    def contains(self, day: date) -> bool:
        return self.starts_on <= day <= self.ends_on


def financial_year(start_year: int, start_month: int) -> FinancialYear:
    """The financial year starting on 1 ``start_month`` ``start_year``."""
    if start_month not in FINANCIAL_YEAR_START_MONTHS:
        raise ValueError(f"A financial year starts in April (4) or July (7), not month {start_month}")
    if not MIN_FINANCIAL_YEAR <= start_year <= MAX_FINANCIAL_YEAR:
        raise ValueError(f"The financial year must start from {MIN_FINANCIAL_YEAR} to {MAX_FINANCIAL_YEAR}")
    starts_on = date(start_year, start_month, 1)
    ends_on = date(start_year + 1, start_month, 1) - timedelta(days=1)
    return FinancialYear(
        start_year=start_year,
        start_month=start_month,
        starts_on=starts_on,
        ends_on=ends_on,
        label=f"{start_year}/{(start_year + 1) % 100:02d}",
    )


def financial_year_of(day: date, start_month: int) -> FinancialYear:
    """The financial year containing ``day`` (a SAST date) for an Authority starting in ``start_month``."""
    return financial_year(day.year if day.month >= start_month else day.year - 1, start_month)


def is_rand_amount(value: Decimal, minimum: Decimal, maximum: Decimal) -> bool:
    """Finite, in Rand and cents (at most 2 decimal places) and within ``minimum``..``maximum``."""
    try:
        return value.is_finite() and minimum <= value <= maximum and value == value.quantize(CENT)
    except InvalidOperation:
        return False


def is_budget_amount(value: Decimal) -> bool:
    """A valid Budget_Allocation or Geographic_Unit amount (12.3)."""
    return is_rand_amount(value, MIN_BUDGET, MAX_BUDGET)


def rand(value: Decimal) -> str:
    """``R1,234,567.80``."""
    return f"R{value.quantize(CENT, rounding=ROUND_HALF_UP):,.2f}"


def percentage_used(spend: Decimal, budget: Decimal | None) -> Decimal | None:
    """Spend as a percentage of the Budget_Allocation to 1 decimal place; ``None`` without a budget."""
    if budget is None or budget <= 0:
        return None
    return (spend * 100 / budget).quantize(_TENTH, rounding=ROUND_HALF_UP)


def exceeds_alert_threshold(spend: Decimal, budget: Decimal | None) -> bool:
    """Whether Spend exceeds 90% of the Budget_Allocation (12.7), compared exactly."""
    return budget is not None and budget > 0 and spend * 100 > budget * ALERT_THRESHOLD_PCT


def per_unit(spend: Decimal, divisor: Decimal | int) -> Decimal | None:
    """``spend / divisor`` to 2 decimal places; ``None`` ("not available") for a zero divisor (12.6)."""
    divisor = Decimal(divisor)
    if divisor <= 0:
        return None
    return (spend / divisor).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class RepairTotals:
    """What cost per repair and cost per square metre are computed from (12.6)."""

    spend: Decimal = _ZERO
    repairs: int = 0
    """Repairs with a repair cost above R0.00."""
    area_m2: Decimal = _ZERO
    """Area of those repairs."""

    @property
    def cost_per_repair(self) -> Decimal | None:
        return per_unit(self.spend, self.repairs)

    @property
    def cost_per_m2(self) -> Decimal | None:
        return per_unit(self.spend, self.area_m2)


def repair_totals(lines: list[tuple[Decimal, Decimal]] | tuple[tuple[Decimal, Decimal], ...]) -> RepairTotals:
    """Totals of ``(repair_cost, area_m2)`` lines.

    Spend is the sum of every repair cost. A repair at R0.00 (warranty rework, 11.4 and 11.7)
    adds nothing to Spend and is left out of both divisors: it is not counted as a repair, and
    its area is not counted again, because the original repair of the same pothole was.
    """
    spend = sum((cost for cost, _ in lines), _ZERO)
    paid = [(cost, area) for cost, area in lines if cost > 0]
    return RepairTotals(spend=spend, repairs=len(paid), area_m2=sum((area for _, area in paid), _ZERO))


__all__ = [
    "ALERT_THRESHOLD_PCT",
    "APRIL",
    "APRIL_START_TYPES",
    "FINANCIAL_YEAR_START_MONTHS",
    "JULY",
    "MAX_BUDGET",
    "MAX_FINANCIAL_YEAR",
    "MIN_BUDGET",
    "MIN_FINANCIAL_YEAR",
    "NOT_AVAILABLE",
    "FinancialYear",
    "RepairTotals",
    "default_start_month",
    "exceeds_alert_threshold",
    "financial_year",
    "financial_year_of",
    "is_budget_amount",
    "is_rand_amount",
    "per_unit",
    "percentage_used",
    "rand",
    "repair_totals",
]
