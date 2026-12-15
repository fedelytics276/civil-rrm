"""The additive Campaign_Metrics of one Campaign Incident fact, in Python and as SQL.

Each :class:`~roadfix_common.domain.DashboardMetric` except ``budget allocation`` is a count or
Rand sum over per-Incident facts. :data:`METRIC_SQL` gives the SQL aggregate over facts aliased
``f`` that the worker stores per Settlement_Area; :func:`fact_contribution` and
:func:`sum_metrics` give the same values in Python, so the definitions can be tested without a
database and reused by the metrics API. Because every value is a sum over facts, the value of a
set of Settlement_Areas is the sum of their values (roll-up invariant, Requirement 3.9).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from roadfix_common.domain import (
    OPEN_INCIDENT_STATUSES,
    CampaignInclusion,
    DashboardMetric,
    DomainModel,
    FirstDetectionSource,
    IncidentStatus,
    Severity,
)

M = DashboardMetric
REPAIRED_STATUSES: frozenset[IncidentStatus] = frozenset({IncidentStatus.REPAIRED, IncidentStatus.CLOSED})
"""Statuses counted as repaired for the SLA compliance rate and cost per repair (3.7, 3.8)."""
FACT_METRICS: tuple[DashboardMetric, ...] = tuple(m for m in DashboardMetric if m is not M.BUDGET_ALLOCATION)
"""Metrics computed from Incident facts; ``budget allocation`` comes from the budget facts."""
LEAF_METRICS: tuple[DashboardMetric, ...] = tuple(DashboardMetric)
UNLOCATED_METRICS: tuple[DashboardMetric, ...] = FACT_METRICS

_STATUS_METRICS = {
    IncidentStatus.RECEIVED: M.STATUS_RECEIVED,
    IncidentStatus.VERIFIED: M.STATUS_VERIFIED,
    IncidentStatus.ASSIGNED: M.STATUS_ASSIGNED,
    IncidentStatus.SCHEDULED: M.STATUS_SCHEDULED,
    IncidentStatus.REPAIRED: M.STATUS_REPAIRED,
    IncidentStatus.CLOSED: M.STATUS_CLOSED,
    IncidentStatus.REJECTED: M.STATUS_REJECTED,
}
_SEVERITY_METRICS = {
    Severity.LOW: M.OPEN_LOW,
    Severity.MEDIUM: M.OPEN_MEDIUM,
    Severity.HIGH: M.OPEN_HIGH,
    Severity.CRITICAL: M.OPEN_CRITICAL,
}
_ZERO = Decimal("0")


class IncidentFact(DomainModel):
    """One Campaign Incident as held in ``dashboard_incident_fact``.

    ``settlement_area_id`` is ``None`` for an unlocated Incident, which counts only towards the
    separate unlocated bucket (1.6, 3.9).
    """

    campaign_id: UUID
    incident_id: UUID
    inclusion: CampaignInclusion
    status: IncidentStatus
    severity: Severity | None
    province_id: str | None
    municipality_id: str | None
    settlement_area_id: str | None
    authority_id: str | None
    source_type: FirstDetectionSource
    reported_at: datetime
    reported_on: date
    verified_at: datetime | None
    repaired_at: datetime | None
    sla_breach_marked_at: datetime | None
    sla_breach_repair_due_at: datetime | None
    repaired_within_sla: bool
    spend: Decimal

    @property
    def is_unlocated(self) -> bool:
        return self.settlement_area_id is None


def fact_contribution(fact: IncidentFact) -> dict[DashboardMetric, Decimal]:
    """What one fact adds to each of :data:`FACT_METRICS`."""
    is_open = fact.status in OPEN_INCIDENT_STATUSES
    repaired = fact.status in REPAIRED_STATUSES
    breached = fact.sla_breach_marked_at is not None
    flags: dict[DashboardMetric, bool] = {
        M.INCIDENTS: True,
        M.OPEN_BACKLOG: is_open,
        **{metric: fact.status is status for status, metric in _STATUS_METRICS.items()},
        **{metric: is_open and fact.severity is severity for severity, metric in _SEVERITY_METRICS.items()},
        M.OPEN_UNGRADED: is_open and fact.severity is None,
        M.REPAIRED: repaired,
        M.REPAIRED_WITHIN_SLA: fact.repaired_within_sla,
        M.SLA_DIVISOR: repaired or breached,
        M.SLA_BREACH: breached,
        M.SLA_BREACH_OPEN: breached and is_open,
        M.VERIFIED: fact.verified_at is not None,
        M.REMOTELY_DETECTED: fact.source_type.is_remote,
    }
    values = {metric: Decimal(int(flag)) for metric, flag in flags.items()}
    values[M.SPEND] = fact.spend
    return {metric: values[metric] for metric in FACT_METRICS}


def sum_metrics(
    facts: Iterable[IncidentFact], budget_allocation: Decimal = _ZERO
) -> dict[DashboardMetric, Decimal]:
    """The additive metrics of a set of facts and a Budget_Allocation amount."""
    totals = dict.fromkeys(LEAF_METRICS, _ZERO)
    for fact in facts:
        for metric, value in fact_contribution(fact).items():
            totals[metric] += value
    totals[M.BUDGET_ALLOCATION] = budget_allocation
    return totals


def add_metrics(*parts: Mapping[DashboardMetric, Decimal]) -> dict[DashboardMetric, Decimal]:
    """Sum metric maps, as a parent sums its children (missing metrics count as zero)."""
    totals = dict.fromkeys(LEAF_METRICS, _ZERO)
    for part in parts:
        for metric, value in part.items():
            totals[metric] += value
    return totals


# --- SQL ------------------------------------------------------------------------------------


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Iterable[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in sorted(values))})"


_OPEN = _in("f.status", OPEN_INCIDENT_STATUSES)
_REPAIRED = _in("f.status", REPAIRED_STATUSES)
_BREACHED = "f.sla_breach_marked_at IS NOT NULL"


def _count(condition: str | None = None) -> str:
    return "count(*)" if condition is None else f"count(*) FILTER (WHERE {condition})"


METRIC_SQL: dict[DashboardMetric, str] = {
    M.INCIDENTS: _count(),
    M.OPEN_BACKLOG: _count(_OPEN),
    **{metric: _count(f"f.status = {_literal(status.value)}") for status, metric in _STATUS_METRICS.items()},
    **{
        metric: _count(f"{_OPEN} AND f.severity = {_literal(severity.value)}")
        for severity, metric in _SEVERITY_METRICS.items()
    },
    M.OPEN_UNGRADED: _count(f"{_OPEN} AND f.severity IS NULL"),
    M.REPAIRED: _count(_REPAIRED),
    M.REPAIRED_WITHIN_SLA: _count("f.repaired_within_sla"),
    M.SLA_DIVISOR: _count(f"{_REPAIRED} OR {_BREACHED}"),
    M.SLA_BREACH: _count(_BREACHED),
    M.SLA_BREACH_OPEN: _count(f"{_BREACHED} AND {_OPEN}"),
    M.VERIFIED: _count("f.verified_at IS NOT NULL"),
    M.REMOTELY_DETECTED: _count(f"f.source_type <> {_literal(FirstDetectionSource.REPORT.value)}"),
    M.SPEND: "COALESCE(sum(f.spend), 0)",
}
"""SQL aggregate over ``dashboard_incident_fact f`` for each of :data:`FACT_METRICS`."""
assert set(METRIC_SQL) == set(FACT_METRICS)

FILTERED_COLUMNS: dict[str, DashboardMetric] = {
    "incidents": M.INCIDENTS,
    "verified": M.VERIFIED,
    "repaired": M.REPAIRED,
    "repaired_within_sla": M.REPAIRED_WITHIN_SLA,
    "sla_divisor": M.SLA_DIVISOR,
    "sla_breach": M.SLA_BREACH,
    "spend": M.SPEND,
}
"""Value columns of ``dashboard_filtered_aggregate`` and the metric each holds."""


__all__ = [
    "FACT_METRICS",
    "FILTERED_COLUMNS",
    "LEAF_METRICS",
    "METRIC_SQL",
    "REPAIRED_STATUSES",
    "UNLOCATED_METRICS",
    "IncidentFact",
    "add_metrics",
    "fact_contribution",
    "sum_metrics",
]
