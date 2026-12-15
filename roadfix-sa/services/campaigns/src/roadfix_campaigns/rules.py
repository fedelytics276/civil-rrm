"""Pure Campaign rules: definition validation, SAST windows and status transitions (Requirements 2.1-2.4, 2.8, 2.9).

**Definition (2.1-2.4).** A Campaign definition has a name of 1 to 100 characters, a start date
no more than 365 days after the submission date, an end date on or after the start date, a
geographic scope and at least one target. The scope is the nation, one or more Provinces, or
one or more Municipalities (Metro, District or Local), each a node of the Geographic_Hierarchy
and all of one level. A target names a Geographic_Unit in the scope (a scope unit or a unit
below one), a measure and a value: Incidents repaired (whole number 1 to 1,000,000), median
repair time of one Severity (whole hours 1 to 8,760, as the repair SLA hours of Requirement
18.3) or SLA compliance rate (0% to 100%, to one decimal place). :func:`definition_errors`
returns every failing field at once.

**Window and status (2.1, 2.8, 2.9).** A Campaign runs from 00:00:00 SAST on the start date
(``starts_at``) up to, not including, 00:00:00 SAST on the day after the end date
(``ends_at``); its Campaign_Metrics are frozen as they stood at 23:59:59 SAST on the end date.
It is created "scheduled" when the start date is after the current SAST date and "active"
otherwise; :func:`due_status` gives the status it should have at a moment, never moving back.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from roadfix_common.clock import SAST, to_sast
from roadfix_common.domain import CampaignStatus, CampaignTargetMeasure, DomainModel, GeographicLevel, Severity

MAX_NAME_LENGTH = 100
MAX_START_AHEAD_DAYS = 365
MAX_SCOPE_UNITS = 1000
MAX_TARGETS = 5000
SCOPE_LEVELS: frozenset[GeographicLevel] = frozenset(
    {GeographicLevel.NATIONAL, GeographicLevel.PROVINCE, GeographicLevel.MUNICIPALITY}
)
TARGET_RANGES: Mapping[CampaignTargetMeasure, tuple[Decimal, Decimal]] = {
    CampaignTargetMeasure.INCIDENTS_REPAIRED: (Decimal(1), Decimal(1_000_000)),
    CampaignTargetMeasure.MEDIAN_REPAIR_TIME: (Decimal(1), Decimal(8760)),
    CampaignTargetMeasure.SLA_COMPLIANCE_RATE: (Decimal(0), Decimal(100)),
}
_ONE_DECIMAL = Decimal("0.1")
_LAST_SECOND = timedelta(seconds=1)


class FieldError(DomainModel):
    field: str
    message: str


# --- Input --------------------------------------------------------------------------------------

UnitId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class CampaignTargetIn(BaseModel):
    """One target of a Campaign definition (2.3). Missing values are reported by :func:`definition_errors`."""

    model_config = ConfigDict(extra="forbid")

    geographic_unit_id: UnitId | None = None
    measure: CampaignTargetMeasure | None = None
    severity: Severity | None = Field(None, description="Only for the median repair time")
    value: Decimal | None = Field(None, allow_inf_nan=False)


class CampaignDefinitionIn(BaseModel):
    """``POST /campaigns`` body (2.1). Missing values are reported by :func:`definition_errors`."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    scope: list[UnitId] | None = Field(
        None,
        max_length=MAX_SCOPE_UNITS,
        description="Geographic_Unit ids: the national node, Provinces or Municipalities (one level)",
    )
    targets: list[CampaignTargetIn] | None = Field(None, max_length=MAX_TARGETS)


# --- Window and status --------------------------------------------------------------------------


def day_start(day: date) -> datetime:
    """00:00:00 SAST on ``day``."""
    return datetime.combine(day, time(0, 0), tzinfo=SAST)


@dataclass(frozen=True, slots=True)
class CampaignWindow:
    starts_at: datetime
    """00:00:00 SAST on the start date."""
    ends_at: datetime
    """00:00:00 SAST on the day after the end date; the Campaign runs up to, not including, it."""

    @property
    def metrics_frozen_at(self) -> datetime:
        """23:59:59 SAST on the end date (2.8)."""
        return self.ends_at - _LAST_SECOND


def campaign_window(start_date: date, end_date: date) -> CampaignWindow:
    if end_date < start_date:
        raise ValueError(f"end date {end_date} is earlier than start date {start_date}")
    return CampaignWindow(starts_at=day_start(start_date), ends_at=day_start(end_date + timedelta(days=1)))


def initial_status(start_date: date, today: date) -> CampaignStatus:
    """"scheduled" when the start date is after ``today`` (SAST), else "active" (2.1)."""
    return CampaignStatus.SCHEDULED if start_date > today else CampaignStatus.ACTIVE


def due_status(current: CampaignStatus, window: CampaignWindow, now: datetime) -> CampaignStatus:
    """The status a Campaign should have at ``now``: closed from ``ends_at`` (2.8), active from
    ``starts_at`` (2.9); a status never moves back."""
    moment = to_sast(now)
    if current is CampaignStatus.CLOSED or moment >= window.ends_at:
        return CampaignStatus.CLOSED
    if current is CampaignStatus.ACTIVE or moment >= window.starts_at:
        return CampaignStatus.ACTIVE
    return CampaignStatus.SCHEDULED


# --- Validation ---------------------------------------------------------------------------------


def _number(value: Decimal) -> str:
    return format(value.normalize(), "f") if value == value.to_integral_value() else format(value, "f")


def target_value_error(measure: CampaignTargetMeasure, value: Decimal) -> str | None:
    """Why ``value`` is outside the range of ``measure`` (2.3), or ``None``."""
    low, high = TARGET_RANGES[measure]
    in_range = value.is_finite() and low <= value <= high
    shown = _number(value) if value.is_finite() else str(value)
    match measure:
        case CampaignTargetMeasure.INCIDENTS_REPAIRED:
            if not (in_range and value == value.to_integral_value()):
                return f"The number of Incidents repaired {shown} is not a whole number from 1 to 1,000,000"
        case CampaignTargetMeasure.MEDIAN_REPAIR_TIME:
            if not (in_range and value == value.to_integral_value()):
                return f"The median repair time of {shown} hours is not a whole number of hours from 1 to 8,760"
        case CampaignTargetMeasure.SLA_COMPLIANCE_RATE:
            if not (in_range and value == value.quantize(_ONE_DECIMAL)):
                return f"The SLA compliance rate {shown}% is not from 0% to 100% to one decimal place"
    return None


def scope_errors(scope: list[str], units: Mapping[str, GeographicLevel]) -> list[FieldError]:
    """Every failing value of the geographic scope (2.2, 2.4)."""
    if not scope:
        return [
            FieldError(
                field="scope",
                message="A geographic scope is required: the nation, one or more Provinces or one or more Municipalities",
            )
        ]
    errors: list[FieldError] = []
    seen: set[str] = set()
    levels: set[GeographicLevel] = set()
    for index, unit in enumerate(scope):
        field = f"scope[{index}]"
        if unit in seen:
            errors.append(FieldError(field=field, message=f"The Geographic_Unit {unit} is named more than once"))
        elif unit not in units:
            errors.append(FieldError(field=field, message=f"No Geographic_Unit has identifier {unit}"))
        elif units[unit] not in SCOPE_LEVELS:
            errors.append(
                FieldError(
                    field=field,
                    message=f"The Geographic_Unit {unit} is a {units[unit].value}; the scope is the nation,"
                    " Provinces or Municipalities",
                )
            )
        else:
            levels.add(units[unit])
        seen.add(unit)
    if len(levels) > 1:
        named = ", ".join(level.value for level in GeographicLevel if level in levels)
        errors.append(
            FieldError(
                field="scope",
                message=f"The scope mixes levels ({named}); use the nation, Provinces only or Municipalities only",
            )
        )
    return errors


def scope_level(scope: list[str], units: Mapping[str, GeographicLevel]) -> GeographicLevel:
    """The level of a valid scope."""
    return units[scope[0]]


def definition_errors(
    definition: CampaignDefinitionIn,
    today: date,
    units: Mapping[str, GeographicLevel],
    within_scope: Mapping[str, bool],
) -> list[FieldError]:
    """Every failing field of a Campaign definition (2.4); empty when the Campaign can be created.

    ``units`` maps each known Geographic_Unit named in the scope or targets to its level; a unit
    missing from it does not exist. ``within_scope`` maps each known target unit to whether it is
    a scope unit or below one; it is only consulted when the scope itself is valid.
    """
    errors: list[FieldError] = []
    name = definition.name
    if not name:
        errors.append(FieldError(field="name", message="A Campaign name is required"))
    elif len(name) > MAX_NAME_LENGTH:
        errors.append(
            FieldError(field="name", message=f"The Campaign name has {len(name)} characters; use 1 to {MAX_NAME_LENGTH}")
        )
    start, end = definition.start_date, definition.end_date
    if start is None:
        errors.append(FieldError(field="start_date", message="A start date is required"))
    elif start > today + timedelta(days=MAX_START_AHEAD_DAYS):
        errors.append(
            FieldError(
                field="start_date",
                message=f"The start date {start} is more than {MAX_START_AHEAD_DAYS} days after {today}",
            )
        )
    if end is None:
        errors.append(FieldError(field="end_date", message="An end date is required"))
    elif start is not None and end < start:
        errors.append(FieldError(field="end_date", message=f"The end date {end} is earlier than the start date {start}"))

    scope = definition.scope or []
    scope_failures = scope_errors(scope, units)
    errors.extend(scope_failures)

    targets = definition.targets or []
    if not targets:
        errors.append(FieldError(field="targets", message="At least one target is required"))
    seen: set[tuple[str | None, CampaignTargetMeasure, Severity | None]] = set()
    for index, target in enumerate(targets):
        prefix = f"targets[{index}]"
        unit = target.geographic_unit_id
        if unit is None:
            errors.append(FieldError(field=f"{prefix}.geographic_unit_id", message="A Geographic_Unit is required"))
        elif unit not in units:
            errors.append(
                FieldError(field=f"{prefix}.geographic_unit_id", message=f"No Geographic_Unit has identifier {unit}")
            )
        elif not scope_failures and not within_scope.get(unit, False):
            errors.append(
                FieldError(
                    field=f"{prefix}.geographic_unit_id",
                    message=f"The Geographic_Unit {unit} is outside the Campaign geographic scope",
                )
            )
        measure = target.measure
        if measure is None:
            errors.append(FieldError(field=f"{prefix}.measure", message="A target measure is required"))
        elif measure is CampaignTargetMeasure.MEDIAN_REPAIR_TIME and target.severity is None:
            errors.append(
                FieldError(field=f"{prefix}.severity", message="A median repair time target needs a Severity")
            )
        elif measure is not CampaignTargetMeasure.MEDIAN_REPAIR_TIME and target.severity is not None:
            errors.append(
                FieldError(field=f"{prefix}.severity", message=f"A {measure.value} target has no Severity")
            )
        if target.value is None:
            errors.append(FieldError(field=f"{prefix}.value", message="A target value is required"))
        elif measure is not None and (message := target_value_error(measure, target.value)) is not None:
            errors.append(FieldError(field=f"{prefix}.value", message=message))
        if measure is not None:
            key = (unit, measure, target.severity)
            if key in seen:
                errors.append(
                    FieldError(
                        field=prefix,
                        message="The Geographic_Unit already has a target for this measure"
                        + (f" and Severity {target.severity.value}" if target.severity else ""),
                    )
                )
            seen.add(key)
    return errors


def submitted_values(payload: Any) -> Any:
    """The values as entered, returned with a rejection so they can be corrected (2.4)."""
    if isinstance(payload, BaseModel):
        return payload.model_dump(mode="json")
    return payload


__all__ = [
    "MAX_NAME_LENGTH",
    "MAX_SCOPE_UNITS",
    "MAX_START_AHEAD_DAYS",
    "MAX_TARGETS",
    "SCOPE_LEVELS",
    "TARGET_RANGES",
    "CampaignDefinitionIn",
    "CampaignTargetIn",
    "CampaignWindow",
    "FieldError",
    "campaign_window",
    "day_start",
    "definition_errors",
    "due_status",
    "initial_status",
    "scope_errors",
    "scope_level",
    "submitted_values",
    "target_value_error",
]
