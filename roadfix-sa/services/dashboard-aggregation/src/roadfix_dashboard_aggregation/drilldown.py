"""What the Campaign_Dashboard shows for one Geographic_Unit, computed from additive sums
(Requirements 3.5-3.12, 3.16; design: Roll-up aggregation model).

Pure: no database. :mod:`~roadfix_dashboard_aggregation.metrics_service` sums the additive
metrics of a unit through ``geographic_closure`` and hands them to :func:`unit_metrics`, which
derives every non-additive value (SLA compliance rate, Spend as a share of Budget_Allocation,
cost per repair, backlog per 100 km) from that unit's own sums, never from its children's
ratios (design Property 6). A ratio whose divisor is zero is :data:`NO_DATA` (Property 7).

Rounding: percentages and backlog density to one decimal place, Rand to the cent, median hours
to one decimal place; halves round up.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID

from pydantic import model_validator
from roadfix_common.domain import (
    CampaignStatus,
    CampaignTargetMeasure,
    DashboardMetric,
    DomainModel,
    GeographicLevel,
    IncidentStatus,
    MunicipalityType,
    SettlementArea,
    Severity,
)

M = DashboardMetric
NO_DATA = "no data"
NO_TARGET = "no target"
NOT_GRADED = "not graded"
UNLOCATED = "unlocated"
NoData = Literal["no data"]
NoTarget = Literal["no target"]

DISPLAYED_STATUSES: tuple[IncidentStatus, ...] = (
    IncidentStatus.RECEIVED,
    IncidentStatus.VERIFIED,
    IncidentStatus.ASSIGNED,
    IncidentStatus.SCHEDULED,
    IncidentStatus.REPAIRED,
    IncidentStatus.CLOSED,
)
"""The repair statuses counted per unit (3.5)."""
_STATUS_METRICS = {
    IncidentStatus.RECEIVED: M.STATUS_RECEIVED,
    IncidentStatus.VERIFIED: M.STATUS_VERIFIED,
    IncidentStatus.ASSIGNED: M.STATUS_ASSIGNED,
    IncidentStatus.SCHEDULED: M.STATUS_SCHEDULED,
    IncidentStatus.REPAIRED: M.STATUS_REPAIRED,
    IncidentStatus.CLOSED: M.STATUS_CLOSED,
}
_SEVERITY_METRICS = {
    Severity.LOW: M.OPEN_LOW,
    Severity.MEDIUM: M.OPEN_MEDIUM,
    Severity.HIGH: M.OPEN_HIGH,
    Severity.CRITICAL: M.OPEN_CRITICAL,
}
_ONE_PLACE = Decimal("0.1")
_CENT = Decimal("0.01")
_KM = Decimal("0.001")
_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
ROAD_CLASSES = range(1, 6)
"""Functional road classes 1 (principal arterial) to 5 (local), as in the Risk_Engine."""


def _round(value: Decimal, places: Decimal) -> Decimal:
    return value.quantize(places, rounding=ROUND_HALF_UP)


def percent(numerator: Decimal | int, divisor: Decimal | int) -> Decimal | NoData:
    """``numerator / divisor`` as a percentage to one decimal place; "no data" for a zero divisor."""
    if divisor == 0:
        return NO_DATA
    return _round(Decimal(numerator) * _HUNDRED / Decimal(divisor), _ONE_PLACE)


# --- Backlog density map (3.11) -------------------------------------------------------------

BACKLOG_BAND_BOUNDARIES: tuple[Decimal, ...] = (Decimal(10), Decimal(25), Decimal(50), Decimal(100))
"""Lower bounds of bands 2 to 5 of open backlog per 100 km of paved road; band 1 starts at 0."""


class BacklogBand(DomainModel):
    """One map colour band: ``lower`` <= value < ``upper`` (``upper`` ``None``: no upper bound)."""

    band: int
    lower: Decimal
    upper: Decimal | None
    label: str


class MapLegend(DomainModel):
    unit: str = "open Campaign Incidents per 100 km of paved road"
    bands: tuple[BacklogBand, ...]
    no_data: str = "paved road length zero or unknown"


def backlog_legend(boundaries: Sequence[Decimal] = BACKLOG_BAND_BOUNDARIES) -> MapLegend:
    """The legend: at least 5 bands with their numeric boundaries (3.11)."""
    lowers = (_ZERO, *boundaries)
    bands = []
    for index, lower in enumerate(lowers):
        upper = lowers[index + 1] if index + 1 < len(lowers) else None
        label = f"{lower} to under {upper}" if upper is not None else f"{lower} or more"
        bands.append(BacklogBand(band=index + 1, lower=lower, upper=upper, label=label))
    return MapLegend(bands=tuple(bands))


def backlog_band(value: Decimal | NoData, boundaries: Sequence[Decimal] = BACKLOG_BAND_BOUNDARIES) -> int | NoData:
    """The band of a backlog density; "no data" when the density is "no data"."""
    if value == NO_DATA:
        return NO_DATA
    assert isinstance(value, Decimal)
    return 1 + sum(1 for bound in boundaries if value >= bound)


# --- Metrics of one unit --------------------------------------------------------------------


class UnitMetrics(DomainModel):
    """The Campaign_Metrics of one Geographic_Unit (or of the unlocated bucket)."""

    incidents: int
    """Campaign Incidents identified."""
    open_backlog: int
    status_counts: dict[IncidentStatus, int]
    """Per repair status (3.5)."""
    severity_mix: dict[str, int]
    """Open Campaign Incidents per Severity and ``not graded`` (3.6)."""
    repaired: int
    """Status repaired or closed: the divisor of cost per repair (3.8)."""
    repaired_within_sla: int
    sla_divisor: int
    """Repaired or marked with an SLA_Breach: the divisor of the SLA compliance rate (3.7)."""
    sla_compliance_rate: Decimal | NoData
    sla_breaches: int
    sla_breaches_open: int
    """Marked with an SLA_Breach and not repaired: the length of the SLA breach list (8.6)."""
    verified: int
    remotely_detected: int
    budget_allocation: Decimal
    """Rand recorded against this unit or any unit below it, each amount counted once."""
    budget_allocation_unsplit: Decimal
    """The part of ``budget_allocation`` recorded against this unit (for a Province also its
    District Municipalities) and so not in any child shown: parent = sum of children + this."""
    spend: Decimal
    spend_percent_of_budget: Decimal | NoData
    cost_per_repair: Decimal | NoData
    paved_road_km: Decimal | None
    """``None``: unknown (no Municipality boundary loaded)."""
    backlog_per_100km: Decimal | NoData
    backlog_band: int | NoData


def unit_metrics(
    sums: Mapping[DashboardMetric, Decimal],
    *,
    budget_allocation: Decimal = _ZERO,
    budget_unsplit: Decimal = _ZERO,
    paved_km: Decimal | None = None,
    boundaries: Sequence[Decimal] = BACKLOG_BAND_BOUNDARIES,
) -> UnitMetrics:
    """Every Campaign_Metric of a unit from its additive sums (missing metrics are zero).

    ``sums[BUDGET_ALLOCATION]`` is ignored: the Budget_Allocation comes from ``budget_allocation``,
    which also covers amounts recorded above Settlement_Area level.
    """

    def count(metric: DashboardMetric) -> int:
        return int(sums.get(metric, _ZERO))

    spend = _round(Decimal(sums.get(M.SPEND, _ZERO)), _CENT)
    budget = _round(Decimal(budget_allocation), _CENT)
    repaired = count(M.REPAIRED)
    backlog = count(M.OPEN_BACKLOG)
    km = None if paved_km is None else _round(Decimal(paved_km), _KM)
    density: Decimal | NoData = NO_DATA if not km else _round(Decimal(backlog) * _HUNDRED / km, _ONE_PLACE)
    return UnitMetrics(
        incidents=count(M.INCIDENTS),
        open_backlog=backlog,
        status_counts={status: count(metric) for status, metric in _STATUS_METRICS.items()},
        severity_mix={
            **{severity.value: count(metric) for severity, metric in _SEVERITY_METRICS.items()},
            NOT_GRADED: count(M.OPEN_UNGRADED),
        },
        repaired=repaired,
        repaired_within_sla=count(M.REPAIRED_WITHIN_SLA),
        sla_divisor=count(M.SLA_DIVISOR),
        sla_compliance_rate=percent(count(M.REPAIRED_WITHIN_SLA), count(M.SLA_DIVISOR)),
        sla_breaches=count(M.SLA_BREACH),
        sla_breaches_open=count(M.SLA_BREACH_OPEN),
        verified=count(M.VERIFIED),
        remotely_detected=count(M.REMOTELY_DETECTED),
        budget_allocation=budget,
        budget_allocation_unsplit=_round(Decimal(budget_unsplit), _CENT),
        spend=spend,
        spend_percent_of_budget=percent(spend, budget),
        cost_per_repair=NO_DATA if repaired == 0 else _round(spend / repaired, _CENT),
        paved_road_km=km,
        backlog_per_100km=density,
        backlog_band=backlog_band(density, boundaries),
    )


# --- Targets (3.10) -------------------------------------------------------------------------

_MEASURE_ORDER = {measure: index for index, measure in enumerate(CampaignTargetMeasure)}
_SEVERITY_ORDER = {severity: index for index, severity in enumerate(Severity)}


@dataclass(frozen=True, slots=True)
class TargetKey:
    """A Campaign target measure; ``severity`` only for the median repair time."""

    measure: CampaignTargetMeasure
    severity: Severity | None = None

    @property
    def sort_key(self) -> tuple[int, int]:
        return _MEASURE_ORDER[self.measure], -1 if self.severity is None else _SEVERITY_ORDER[self.severity]

    @property
    def label(self) -> str:
        return self.measure.value if self.severity is None else f"{self.measure.value} {self.severity.value}"


def target_keys(keys: Iterator[TargetKey] | Sequence[TargetKey]) -> tuple[TargetKey, ...]:
    return tuple(sorted(set(keys), key=lambda k: k.sort_key))


class TargetResult(DomainModel):
    """Target, actual and variance of one measure at one unit; "no target" when none is set."""

    measure: CampaignTargetMeasure
    severity: Severity | None
    target: Decimal | NoTarget
    actual: Decimal | NoData
    variance: Decimal | NoTarget | NoData
    """Actual minus target."""
    variance_percent: Decimal | NoTarget | NoData
    """Variance as a percentage of the target, to one decimal place."""


def target_actual(
    key: TargetKey, metrics: UnitMetrics, medians: Mapping[Severity, Decimal | None]
) -> Decimal | NoData:
    """The actual value of a target measure at a unit."""
    match key.measure:
        case CampaignTargetMeasure.INCIDENTS_REPAIRED:
            return Decimal(metrics.repaired)
        case CampaignTargetMeasure.SLA_COMPLIANCE_RATE:
            return metrics.sla_compliance_rate
        case CampaignTargetMeasure.MEDIAN_REPAIR_TIME:
            assert key.severity is not None
            median = medians.get(key.severity)
            return NO_DATA if median is None else _round(Decimal(median), _ONE_PLACE)
    raise AssertionError(key)  # pragma: no cover - exhaustive match


def target_result(key: TargetKey, target: Decimal | None, actual: Decimal | NoData) -> TargetResult:
    """Variance of ``actual`` against ``target`` (``None``: no target set for the unit)."""
    base = {"measure": key.measure, "severity": key.severity, "actual": actual}
    if target is None:
        return TargetResult(**base, target=NO_TARGET, variance=NO_TARGET, variance_percent=NO_TARGET)
    if actual == NO_DATA:
        return TargetResult(**base, target=target, variance=NO_DATA, variance_percent=NO_DATA)
    assert isinstance(actual, Decimal)
    variance = actual - target
    return TargetResult(**base, target=target, variance=variance, variance_percent=percent(variance, target))


# --- Filters (3.12) -------------------------------------------------------------------------


class MetricsFilters(DomainModel):
    """Filters applied to the Campaign Incidents; empty means no filter.

    The Authority filter also limits the Budget_Allocation figures to those Authorities; the
    other filters describe Incidents only and leave the Budget_Allocation unchanged.
    """

    authorities: tuple[str, ...] = ()
    severities: tuple[Severity, ...] = ()
    reported_from: date | None = None
    """First SAST reporting date, inclusive."""
    reported_to: date | None = None
    """Last SAST reporting date, inclusive."""
    road_classes: tuple[int, ...] = ()
    """Functional class 1 to 5 of the Incident's matched Road_Segment."""

    @model_validator(mode="after")
    def _check(self) -> MetricsFilters:
        if self.reported_from and self.reported_to and self.reported_to < self.reported_from:
            raise ValueError("reported_to is before reported_from")
        bad = [c for c in self.road_classes if c not in ROAD_CLASSES]
        if bad:
            raise ValueError(f"road classes must be 1 to 5, not {bad}")
        if any(not a.strip() for a in self.authorities):
            raise ValueError("an Authority identifier is empty")
        return self

    @property
    def is_empty(self) -> bool:
        return not (self.authorities or self.severities or self.reported_from or self.reported_to or self.road_classes)

    @property
    def needs_facts(self) -> bool:
        """Authority and road class are not keys of the filtered aggregate: read the facts."""
        return bool(self.authorities or self.road_classes)

    def describe(self) -> str:
        """The applied filters as one line, for display and the CSV export."""
        parts = []
        if self.authorities:
            parts.append("Authority: " + ", ".join(sorted(self.authorities)))
        if self.severities:
            parts.append("Severity: " + ", ".join(s.value for s in sorted(self.severities, key=_SEVERITY_ORDER.get)))
        if self.reported_from or self.reported_to:
            start = self.reported_from.isoformat() if self.reported_from else "any"
            end = self.reported_to.isoformat() if self.reported_to else "any"
            parts.append(f"reported: {start} to {end}")
        if self.road_classes:
            parts.append("road class: " + ", ".join(str(c) for c in sorted(set(self.road_classes))))
        return "; ".join(parts) if parts else "none"


# --- The view -------------------------------------------------------------------------------


class UnitView(DomainModel):
    """One displayed Geographic_Unit with its Campaign_Metrics and targets.

    ``key`` is the unit id, ``<District id>:<Urban|Rural>`` for the Urban or Rural total of a
    District's Local Municipalities (3.4), or ``unlocated``. ``metrics`` is ``None`` and
    ``access_limited`` true when the unit is below Province level and outside the user's
    jurisdiction (3.15).
    """

    key: str
    geographic_unit_id: str | None
    name: str
    level: GeographicLevel | None
    """``None`` for the unlocated bucket."""
    municipality_type: MunicipalityType | None = None
    settlement_area: SettlementArea | None = None
    parent_id: str | None = None
    """The unit it is shown under: a Local Municipality's District, otherwise the hierarchy parent."""
    parent_name: str | None = None
    access_limited: bool = False
    metrics: UnitMetrics | None = None
    targets: tuple[TargetResult, ...] = ()
    children: tuple[UnitView, ...] = ()
    """Only for a District in a Province's District group: its Local Municipalities (3.3)."""


class UnitGroup(DomainModel):
    """Child units shown together: ``Province``, ``Metro``, ``District``, ``Local`` or ``Settlement_Area``."""

    name: str
    units: tuple[UnitView, ...]


class CampaignMetricsView(DomainModel):
    """The response of ``GET /campaigns/{id}/metrics`` (3.1-3.12, 3.14, 3.15)."""

    campaign_id: UUID
    campaign_name: str
    campaign_status: CampaignStatus
    last_updated: datetime
    """Every change committed before this SAST time is included (3.14)."""
    filters: MetricsFilters
    filters_applied: str
    unit: UnitView
    path: tuple[UnitView, ...]
    """Ancestors from the national node down to the selected unit's parent (3.2)."""
    groups: tuple[UnitGroup, ...]
    unlocated: UnitView | None = None
    """National node only, for users with a national view (1.6, 3.9)."""
    legend: MapLegend
    access_message: str | None = None

    def displayed(self) -> Iterator[UnitView]:
        """The selected unit, its children (Districts followed by their Locals) and the unlocated bucket."""
        yield self.unit
        for group in self.groups:
            for unit in group.units:
                yield unit
                yield from unit.children
        if self.unlocated is not None:
            yield self.unlocated


class SlaBreach(DomainModel):
    """One row of the SLA breach list (8.6)."""

    incident_id: UUID
    reference_number: str
    """Reference number of the Incident's first Report; the Incident id for a remotely detected Incident."""
    authority_id: str | None
    authority_name: str | None
    severity: Severity | None
    settlement_area_id: str
    settlement_area_name: str
    municipality_id: str
    municipality_name: str
    repair_due_at: datetime
    hours_beyond_sla: Decimal


# --- CSV export (3.16) ----------------------------------------------------------------------

_METRIC_COLUMNS: tuple[tuple[str, str], ...] = (
    ("Campaign Incidents", "incidents"),
    ("open backlog", "open_backlog"),
    *((f"status {s.value}", f"status:{s.value}") for s in DISPLAYED_STATUSES),
    *((f"open {s.value}", f"severity:{s.value}") for s in Severity),
    ("open not graded", f"severity:{NOT_GRADED}"),
    ("repaired or closed", "repaired"),
    ("SLA compliance rate %", "sla_compliance_rate"),
    ("SLA breaches", "sla_breaches"),
    ("SLA breaches not repaired", "sla_breaches_open"),
    ("verified", "verified"),
    ("remotely detected", "remotely_detected"),
    ("Budget_Allocation (R)", "budget_allocation"),
    ("Budget_Allocation not split to child units (R)", "budget_allocation_unsplit"),
    ("Spend (R)", "spend"),
    ("Spend % of Budget_Allocation", "spend_percent_of_budget"),
    ("average cost per repair (R)", "cost_per_repair"),
    ("paved road km", "paved_road_km"),
    ("open backlog per 100 km", "backlog_per_100km"),
    ("map band", "backlog_band"),
)


def _metric_cell(metrics: UnitMetrics, column: str) -> object:
    if column.startswith("status:"):
        return metrics.status_counts[IncidentStatus(column.removeprefix("status:"))]
    if column.startswith("severity:"):
        return metrics.severity_mix[column.removeprefix("severity:")]
    value = getattr(metrics, column)
    return NO_DATA if value is None else value


def _level(unit: UnitView) -> str:
    if unit.level is None:
        return UNLOCATED
    if unit.municipality_type is not None:
        return f"{unit.level.value} ({unit.municipality_type.value})"
    if unit.settlement_area is not None:
        return f"{unit.level.value} ({unit.settlement_area.value})"
    return unit.level.value


def metrics_csv(view: CampaignMetricsView, keys: Sequence[TargetKey]) -> str:
    """One row per displayed unit the user may view (3.16), with the target columns of ``keys``."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    target_columns = [f"{k.label}: {part}" for k in keys for part in ("target", "actual", "variance", "variance %")]
    writer.writerow(
        [
            "Campaign",
            "Geographic_Unit id",
            "Geographic_Unit",
            "level",
            "parent Geographic_Unit",
            *(title for title, _ in _METRIC_COLUMNS),
            *target_columns,
            "applied filters",
            "last updated",
        ]
    )
    for unit in view.displayed():
        if unit.metrics is None:
            continue
        targets = {TargetKey(t.measure, t.severity): t for t in unit.targets}
        cells: list[object] = []
        for key in keys:
            result = targets.get(key)
            if result is None:
                cells += [NO_TARGET, NO_DATA, NO_TARGET, NO_TARGET]
            else:
                cells += [result.target, result.actual, result.variance, result.variance_percent]
        writer.writerow(
            [
                view.campaign_name,
                unit.geographic_unit_id or "",
                unit.name,
                _level(unit),
                unit.parent_name or "",
                *(_metric_cell(unit.metrics, column) for _, column in _METRIC_COLUMNS),
                *cells,
                view.filters_applied,
                view.last_updated.isoformat(),
            ]
        )
    return out.getvalue()


__all__ = [
    "BACKLOG_BAND_BOUNDARIES",
    "DISPLAYED_STATUSES",
    "NOT_GRADED",
    "NO_DATA",
    "NO_TARGET",
    "UNLOCATED",
    "BacklogBand",
    "CampaignMetricsView",
    "MapLegend",
    "MetricsFilters",
    "SlaBreach",
    "TargetKey",
    "TargetResult",
    "UnitGroup",
    "UnitMetrics",
    "UnitView",
    "backlog_band",
    "backlog_legend",
    "metrics_csv",
    "percent",
    "target_actual",
    "target_keys",
    "target_result",
    "unit_metrics",
]
