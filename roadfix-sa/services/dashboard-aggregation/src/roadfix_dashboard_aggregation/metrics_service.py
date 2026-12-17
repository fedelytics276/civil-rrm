"""Reads behind ``GET /campaigns/{id}/metrics`` (Requirements 3.1-3.12, 3.14-3.16, 8.6).

:class:`CampaignMetricsService` reads only the dashboard read tables (revisions ``0017`` and
``0018``), the Geographic_Hierarchy and the Campaign targets, never the operational Incident
rows, except the matched Road_Segment of an Incident for the road class filter.

**Roll-up (3.2-3.4, 3.9).** Every displayed node is a *group*: a Geographic_Unit, or the Urban
or Rural Settlement_Areas of a District's Local Municipalities (3.4). A group's additive
metrics are the sum of its Settlement_Area leaves joined to ``geographic_closure`` (ancestor =
the unit), so a Metro or Local Municipality is its Urban plus Rural, a District its Local
Municipalities, a Province its Metro and Local Municipalities (each Settlement_Area appears
once under a Province, whichever way it is reached) and the nation its Provinces. The
unlocated bucket is never in the tree; it is shown beside the national node to users with a
national view (1.6). Non-additive values are derived from each group's own sums by
:func:`~roadfix_dashboard_aggregation.drilldown.unit_metrics`; the median repair time of a
Severity (2.3 targets) from the group's own facts.

**Leaves by filter (3.12).** No filter: ``dashboard_aggregate`` and
``dashboard_unlocated_aggregate``. Severity and reported dates only: the
``dashboard_filtered_aggregate`` keys. Authority or road class: the per-Incident facts
(``dashboard_incident_fact``; road class from the Incident's matched Road_Segment
``properties.road_class``, 1-5, ``R1``-``R5`` or ``U1``-``U5``). Units with no matching
Incidents show zero counts because the displayed units come from the hierarchy.

**Budget_Allocation recorded above Settlement_Area level.** ``dashboard_budget_fact`` keeps
each split amount at the unit it was recorded against. A unit's ``budget_allocation`` is the
sum of the amounts recorded against it or any unit below it (closure, so each amount counts
once per unit, never twice). The part recorded against the unit itself (for a Province, also
against its District Municipalities, which are not Province children in the roll-up) is shown
as ``budget_allocation_unsplit``: a parent's Budget_Allocation equals the sum of its children's
plus that amount, the same way the national total adds the unlocated bucket. The Urban and
Rural totals of a District hold only amounts recorded against those Settlement_Areas. The
Authority filter applies to the budget; the other filters do not.

**Jurisdiction (3.15).** A user whose ``campaign_dashboard:read`` grant is own-Authority sees
national and Province totals and, below Province level, only units at or below the
jurisdiction (``authority.geographic_unit_id``) of one of their Authorities. Other units are
returned with ``access_limited`` and no metrics, the selection of one is recorded as a
rejected attempt, and the CSV export leaves them out. The unlocated bucket is shown only with a
national view, and the SLA breach list only lists Incidents in the jurisdiction or assigned to
the user's Authority.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from typing import Any
from uuid import UUID

from roadfix_common.auth import AccessControl, DenialReason, Permission, Principal, ResourceRef
from roadfix_common.clock import to_sast
from roadfix_common.domain import (
    OPEN_INCIDENT_STATUSES,
    CampaignStatus,
    CampaignTargetMeasure,
    DashboardMetric,
    FirstDetectionSource,
    GeographicLevel,
    MunicipalityType,
    SettlementArea,
    Severity,
)
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_dashboard_aggregation.drilldown import (
    UNLOCATED,
    CampaignMetricsView,
    MetricsFilters,
    SlaBreach,
    TargetKey,
    TargetResult,
    UnitGroup,
    UnitMetrics,
    UnitView,
    backlog_legend,
    metrics_csv,
    target_actual,
    target_keys,
    target_result,
    unit_metrics,
)
from roadfix_dashboard_aggregation.metrics import FACT_METRICS, METRIC_SQL, REPAIRED_STATUSES

M = DashboardMetric
PERMISSION = Permission.CAMPAIGN_DASHBOARD_READ
RECORD_TYPE = "campaign_metrics"
ACCESS_LIMITED_MESSAGE = (
    "Access is limited to your Authority's jurisdiction: Campaign_Metrics below Province level are shown"
    " only for Geographic_Units in that jurisdiction."
)
DEFAULT_BREACH_LIMIT = 200
MAX_BREACH_LIMIT = 1000


class CampaignMetricsError(LookupError):
    """Base of the metrics API errors."""


class CampaignNotFound(CampaignMetricsError):
    pass


class GeographicUnitNotFound(CampaignMetricsError):
    pass


class CampaignNotStarted(CampaignMetricsError):
    """A scheduled Campaign has no Campaign_Metrics yet."""


class MetricsUnavailable(CampaignMetricsError):
    """The read tables are not built for the Campaign's current status yet (3.17: retry)."""


# --- SQL ------------------------------------------------------------------------------------


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Iterable[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in sorted(values))})"


_OPEN = OPEN_INCIDENT_STATUSES
_PROVINCE = _literal(GeographicLevel.PROVINCE.value)
_DISTRICT = _literal(MunicipalityType.DISTRICT.value)
_BUDGET = _literal(M.BUDGET_ALLOCATION.value)

GROUPS = (
    "unnest(CAST(:group_keys AS text[]), CAST(:group_units AS text[]), CAST(:group_areas AS text[]))"
    " AS g(key, unit_id, area)"
)
"""The displayed groups: key, the Geographic_Unit, and a Settlement_Area type or NULL (all)."""
_IN_GROUP = "gc.ancestor_id = g.unit_id AND (g.area IS NULL OR sa.settlement_area = g.area)"

FACT_FILTER = """(CAST(:authorities AS text[]) IS NULL OR f.authority_id = ANY(CAST(:authorities AS text[])))
      AND (CAST(:severities AS text[]) IS NULL OR f.severity = ANY(CAST(:severities AS text[])))
      AND (CAST(:reported_from AS date) IS NULL OR f.reported_on >= CAST(:reported_from AS date))
      AND (CAST(:reported_to AS date) IS NULL OR f.reported_on <= CAST(:reported_to AS date))"""
"""Fact ``f`` matches the Authority, Severity and reported-date filters (NULL: not applied)."""
ROAD_CLASS = (
    "CAST(substring(upper(btrim(r.properties ->> 'road_class')) from '^[RU]?([1-5])(?:\\.0+)?$') AS integer)"
)
"""Functional class of Road_Segment ``r``, as ``roadfix_risk.parse_road_class`` reads it."""
_ROAD_JOIN = "LEFT JOIN incident i ON i.id = f.incident_id LEFT JOIN road_segment r ON r.id = i.road_segment_id"
_ROAD_FILTER = f"{ROAD_CLASS} = ANY(CAST(:road_classes AS integer[]))"


def _fact_joins(road_class: bool) -> str:
    return _ROAD_JOIN if road_class else ""


def _fact_where(road_class: bool) -> str:
    """Facts of Campaign ``:campaign_id`` matching every filter."""
    condition = f"{FACT_FILTER} AND {_ROAD_FILTER}" if road_class else FACT_FILTER
    return f"f.campaign_id = :campaign_id AND {condition}"


def _fact_from(road_class: bool) -> str:
    return f"dashboard_incident_fact f {_fact_joins(road_class)} WHERE {_fact_where(road_class)}"


def _unpivot(metrics: Sequence[DashboardMetric], source: str) -> str:
    rows = ", ".join(
        f"({_literal(metric.value)}, CAST(COALESCE({source}.m{i}, 0) AS numeric))" for i, metric in enumerate(metrics)
    )
    return f"CROSS JOIN LATERAL (VALUES {rows}) AS m(metric, value)"


_FACT_AGGREGATES = ", ".join(f"{METRIC_SQL[metric]} AS m{i}" for i, metric in enumerate(FACT_METRICS))

STORED_LEAF = (
    "SELECT settlement_area_id, metric, value FROM dashboard_aggregate"
    f" WHERE campaign_id = :campaign_id AND metric <> {_BUDGET}"
)
STORED_UNLOCATED = "SELECT metric, value FROM dashboard_unlocated_aggregate WHERE campaign_id = :campaign_id"


def _filtered_sql(metric: DashboardMetric) -> str:
    """``metric`` over ``dashboard_filtered_aggregate fa`` rows."""
    open_ = _in("fa.status", _OPEN)

    def total(column: str, condition: str | None = None) -> str:
        return f"sum(fa.{column})" if condition is None else f"sum(fa.{column}) FILTER (WHERE {condition})"

    status_metrics = {
        M.STATUS_RECEIVED: "received",
        M.STATUS_VERIFIED: "verified",
        M.STATUS_ASSIGNED: "assigned",
        M.STATUS_SCHEDULED: "scheduled",
        M.STATUS_REPAIRED: "repaired",
        M.STATUS_CLOSED: "closed",
        M.STATUS_REJECTED: "rejected",
    }
    severity_metrics = {M.OPEN_LOW: "Low", M.OPEN_MEDIUM: "Medium", M.OPEN_HIGH: "High", M.OPEN_CRITICAL: "Critical"}
    if metric in status_metrics:
        return total("incidents", f"fa.status = {_literal(status_metrics[metric])}")
    if metric in severity_metrics:
        return total("incidents", f"{open_} AND fa.severity = {_literal(severity_metrics[metric])}")
    return {
        M.INCIDENTS: total("incidents"),
        M.OPEN_BACKLOG: total("incidents", open_),
        M.OPEN_UNGRADED: total("incidents", f"{open_} AND fa.severity IS NULL"),
        M.REPAIRED: total("repaired"),
        M.REPAIRED_WITHIN_SLA: total("repaired_within_sla"),
        M.SLA_DIVISOR: total("sla_divisor"),
        M.SLA_BREACH: total("sla_breach"),
        M.SLA_BREACH_OPEN: total("sla_breach", open_),
        M.VERIFIED: total("verified"),
        M.REMOTELY_DETECTED: total("incidents", f"fa.source_type <> {_literal(FirstDetectionSource.REPORT.value)}"),
        M.SPEND: total("spend"),
    }[metric]


_FILTERED_AGGREGATES = ", ".join(f"{_filtered_sql(metric)} AS m{i}" for i, metric in enumerate(FACT_METRICS))
FILTERED_LEAF = f"""
    SELECT s.settlement_area_id, m.metric, m.value FROM (
        SELECT fa.settlement_area_id, {_FILTERED_AGGREGATES} FROM dashboard_filtered_aggregate fa
        WHERE fa.campaign_id = :campaign_id
          AND (CAST(:severities AS text[]) IS NULL OR fa.severity = ANY(CAST(:severities AS text[])))
          AND (CAST(:reported_from AS date) IS NULL OR fa.reported_on >= CAST(:reported_from AS date))
          AND (CAST(:reported_to AS date) IS NULL OR fa.reported_on <= CAST(:reported_to AS date))
        GROUP BY fa.settlement_area_id
    ) s {_unpivot(FACT_METRICS, "s")}
"""


@cache
def fact_leaf(road_class: bool) -> str:
    """Leaf rows from the facts matching every filter."""
    return f"""
    SELECT s.settlement_area_id, m.metric, m.value FROM (
        SELECT f.settlement_area_id, {_FACT_AGGREGATES} FROM {_fact_from(road_class)}
          AND f.settlement_area_id IS NOT NULL
        GROUP BY f.settlement_area_id
    ) s {_unpivot(FACT_METRICS, "s")}
    """


@cache
def fact_unlocated(road_class: bool) -> str:
    return f"""
    SELECT m.metric, m.value FROM (
        SELECT {_FACT_AGGREGATES} FROM {_fact_from(road_class)} AND f.settlement_area_id IS NULL
    ) s {_unpivot(FACT_METRICS, "s")}
    """


@cache
def rollup(leaf: str) -> Any:
    """(key, metric, value) of every group: the sum of its Settlement_Area leaves."""
    return text(
        f"""
        SELECT g.key, l.metric, sum(l.value) AS value
        FROM ({leaf}) l
        JOIN geographic_closure gc ON gc.descendant_id = l.settlement_area_id
        JOIN geographic_unit sa ON sa.id = l.settlement_area_id
        JOIN {GROUPS} ON {_IN_GROUP}
        GROUP BY g.key, l.metric
        """
    )


_BUDGET_ROLLUP = text(
    f"""
    SELECT g.key, sum(b.amount) AS total,
           COALESCE(sum(b.amount) FILTER (WHERE NOT b.is_settlement_area AND (b.geographic_unit_id = g.unit_id
               OR (anc.level = {_PROVINCE} AND u.municipality_type = {_DISTRICT}))), 0) AS unsplit
    FROM {GROUPS}
    JOIN geographic_unit anc ON anc.id = g.unit_id
    JOIN geographic_closure gc ON gc.ancestor_id = g.unit_id
    JOIN dashboard_budget_fact b ON b.campaign_id = :campaign_id AND b.geographic_unit_id = gc.descendant_id
    JOIN geographic_unit u ON u.id = b.geographic_unit_id
    WHERE (g.area IS NULL OR (b.is_settlement_area AND u.settlement_area = g.area))
      AND (CAST(:authorities AS text[]) IS NULL OR b.authority_id = ANY(CAST(:authorities AS text[])))
    GROUP BY g.key
    """
)
_ROAD_LENGTH_ROLLUP = text(
    f"""
    SELECT g.key, sum(rl.paved_km) AS paved_km
    FROM {GROUPS}
    JOIN geographic_closure gc ON gc.ancestor_id = g.unit_id
    JOIN dashboard_road_length rl ON rl.settlement_area_id = gc.descendant_id
    JOIN geographic_unit sa ON sa.id = rl.settlement_area_id
    WHERE g.area IS NULL OR sa.settlement_area = g.area
    GROUP BY g.key
    """
)
_REPAIRED = _in("f.status", REPAIRED_STATUSES)


@cache
def median_rollup(road_class: bool) -> Any:
    """Median hours from verification to repair per group and Severity (2.3, 17.1 definition)."""
    return text(
        f"""
        SELECT g.key, f.severity,
               percentile_cont(0.5) WITHIN GROUP (
                   ORDER BY GREATEST(extract(epoch FROM f.repaired_at - f.verified_at), 0) / 3600) AS hours
        FROM dashboard_incident_fact f {_fact_joins(road_class)}
        JOIN geographic_closure gc ON gc.descendant_id = f.settlement_area_id
        JOIN geographic_unit sa ON sa.id = f.settlement_area_id
        JOIN {GROUPS} ON {_IN_GROUP}
        WHERE {_fact_where(road_class)}
          AND {_REPAIRED} AND f.verified_at IS NOT NULL AND f.repaired_at IS NOT NULL
          AND f.severity = ANY(CAST(:median_severities AS text[]))
        GROUP BY g.key, f.severity
        """
    )


_CAMPAIGN = text(
    "SELECT c.id, c.name, c.status, c.ends_at, s.campaign_status AS built_status, s.refreshed_at"
    " FROM campaign c LEFT JOIN dashboard_campaign_state s ON s.campaign_id = c.id WHERE c.id = :campaign_id"
)
_NATIONAL = text(f"SELECT id FROM geographic_unit WHERE level = {_literal(GeographicLevel.NATIONAL.value)}")
_UNIT_COLUMNS = "g.id, g.name, g.level, g.municipality_type, g.settlement_area, g.parent_id, g.district_id"
_UNIT = text(f"SELECT {_UNIT_COLUMNS} FROM geographic_unit g WHERE g.id = :id")
_UNITS = text(f"SELECT {_UNIT_COLUMNS} FROM geographic_unit g WHERE g.id = ANY(CAST(:ids AS text[]))")
_ANCESTORS = text(
    f"SELECT {_UNIT_COLUMNS} FROM geographic_closure c JOIN geographic_unit g ON g.id = c.ancestor_id"
    " WHERE c.descendant_id = :id AND c.depth > 0"
)
_CHILDREN = text(
    f"SELECT {_UNIT_COLUMNS} FROM geographic_unit g WHERE g.parent_id = :id OR g.district_id = :id ORDER BY g.name, g.id"
)
_JURISDICTION = text(
    "SELECT DISTINCT geographic_unit_id FROM authority"
    " WHERE id = ANY(CAST(:authorities AS text[])) AND geographic_unit_id IS NOT NULL"
)
_WITHIN = text(
    "SELECT DISTINCT descendant_id FROM geographic_closure"
    " WHERE ancestor_id = ANY(CAST(:jurisdiction AS text[])) AND descendant_id = ANY(CAST(:ids AS text[]))"
)
_TARGETS = text("SELECT geographic_unit_id, measure, severity, value FROM campaign_target WHERE campaign_id = :campaign_id")


@cache
def breach_list(road_class: bool) -> Any:
    """Open, SLA-breached Campaign Incidents below ``:unit_id`` (8.6), most overdue first."""
    return text(
        f"""
        SELECT f.incident_id, COALESCE(rep.reference_number, CAST(f.incident_id AS text)) AS reference_number,
               f.authority_id, a.name AS authority_name, f.severity, f.settlement_area_id,
               sa.name AS settlement_area_name, f.municipality_id, mu.name AS municipality_name,
               f.sla_breach_repair_due_at AS repair_due_at
        FROM dashboard_incident_fact f {_fact_joins(road_class)}
        JOIN geographic_closure gc ON gc.descendant_id = f.settlement_area_id AND gc.ancestor_id = :unit_id
        JOIN geographic_unit sa ON sa.id = f.settlement_area_id
        JOIN geographic_unit mu ON mu.id = f.municipality_id
        LEFT JOIN authority a ON a.id = f.authority_id
        LEFT JOIN LATERAL (
            SELECT p.reference_number FROM report p WHERE p.incident_id = f.incident_id
            ORDER BY p.submitted_at, p.id LIMIT 1
        ) rep ON true
        WHERE {_fact_where(road_class)}
          AND f.sla_breach_marked_at IS NOT NULL AND f.sla_breach_repair_due_at IS NOT NULL AND {_in("f.status", _OPEN)}
          AND (CAST(:jurisdiction AS text[]) IS NULL
               OR f.authority_id = ANY(CAST(:own_authorities AS text[]))
               OR EXISTS (SELECT 1 FROM geographic_closure j WHERE j.ancestor_id = ANY(CAST(:jurisdiction AS text[]))
                          AND j.descendant_id = f.settlement_area_id))
        ORDER BY f.sla_breach_repair_due_at, f.incident_id
        LIMIT :limit
        """
    )


# --- Groups and hierarchy rows --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Unit:
    id: str
    name: str
    level: GeographicLevel
    municipality_type: MunicipalityType | None
    settlement_area: SettlementArea | None
    parent_id: str | None
    district_id: str | None

    @classmethod
    def of(cls, row: Any) -> _Unit:
        return cls(
            id=row.id,
            name=row.name,
            level=GeographicLevel(row.level),
            municipality_type=None if row.municipality_type is None else MunicipalityType(row.municipality_type),
            settlement_area=None if row.settlement_area is None else SettlementArea(row.settlement_area),
            parent_id=row.parent_id,
            district_id=row.district_id,
        )

    @property
    def shown_under(self) -> str | None:
        """A Local Municipality is shown under its District (3.3)."""
        return self.district_id or self.parent_id

    @property
    def rank(self) -> tuple[int, int]:
        levels = list(GeographicLevel)
        kinds = [None, MunicipalityType.METRO, MunicipalityType.DISTRICT, MunicipalityType.LOCAL]
        return levels.index(self.level), kinds.index(self.municipality_type)


@dataclass(frozen=True, slots=True)
class _Group:
    key: str
    unit_id: str
    area: SettlementArea | None = None


@dataclass(slots=True)
class _Layout:
    """What is displayed for a selection, before any metric is read."""

    selected: _Unit
    path: list[_Unit]
    groups: list[tuple[str, list[_Unit]]]
    locals_by_district: dict[str, list[_Unit]] = field(default_factory=dict)
    district_areas: list[_Group] = field(default_factory=list)

    def units(self) -> list[_Unit]:
        found = [self.selected, *self.path]
        for _, units in self.groups:
            found += units
        for units in self.locals_by_district.values():
            found += units
        return found


def _settlement_order(unit: _Unit) -> tuple[int, str]:
    order = {SettlementArea.URBAN: 0, SettlementArea.RURAL: 1, None: 2}
    return order[unit.settlement_area], unit.name


def _layout(connection: Connection, selected: _Unit) -> _Layout:
    path = sorted((_Unit.of(r) for r in connection.execute(_ANCESTORS, {"id": selected.id})), key=lambda u: u.rank)
    children = [_Unit.of(r) for r in connection.execute(_CHILDREN, {"id": selected.id})]
    layout = _Layout(selected=selected, path=path, groups=[])
    match selected.level:
        case GeographicLevel.NATIONAL:
            layout.groups.append((GeographicLevel.PROVINCE.value, children))
        case GeographicLevel.PROVINCE:
            metros = [u for u in children if u.municipality_type is MunicipalityType.METRO]
            districts = [u for u in children if u.municipality_type is MunicipalityType.DISTRICT]
            layout.groups.append((MunicipalityType.METRO.value, metros))
            layout.groups.append((MunicipalityType.DISTRICT.value, districts))
            for local in (u for u in children if u.municipality_type is MunicipalityType.LOCAL):
                assert local.district_id is not None
                layout.locals_by_district.setdefault(local.district_id, []).append(local)
        case GeographicLevel.MUNICIPALITY if selected.municipality_type is MunicipalityType.DISTRICT:
            layout.groups.append((MunicipalityType.LOCAL.value, children))
            layout.district_areas = [_Group(f"{selected.id}:{area.value}", selected.id, area) for area in SettlementArea]
        case GeographicLevel.MUNICIPALITY:
            layout.groups.append((GeographicLevel.SETTLEMENT_AREA.value, sorted(children, key=_settlement_order)))
        case _:
            pass
    return layout


# --- Service --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Metrics:
    sums: dict[str, dict[DashboardMetric, Decimal]]
    budget: dict[str, tuple[Decimal, Decimal]]
    paved: dict[str, Decimal]
    medians: dict[str, dict[Severity, Decimal | None]]


def _params(filters: MetricsFilters) -> dict[str, Any]:
    return {
        "authorities": list(filters.authorities) or None,
        "severities": [s.value for s in filters.severities] or None,
        "reported_from": filters.reported_from,
        "reported_to": filters.reported_to,
        "road_classes": list(filters.road_classes) or None,
    }


def _group_params(groups: Sequence[_Group]) -> dict[str, Any]:
    return {
        "group_keys": [g.key for g in groups],
        "group_units": [g.unit_id for g in groups],
        "group_areas": [None if g.area is None else g.area.value for g in groups],
    }


class CampaignMetricsService:
    """Campaign_Metrics with geographic drill-down, CSV export and the SLA breach list."""

    def __init__(self, factory: sessionmaker[Session], access: AccessControl) -> None:
        self._factory = factory
        self._access = access

    # -- public reads ----------------------------------------------------------------------------

    def metrics(
        self,
        principal: Principal,
        campaign_id: UUID,
        unit_id: str | None = None,
        filters: MetricsFilters | None = None,
    ) -> CampaignMetricsView:
        """The Campaign_Metrics of ``unit_id`` (default: the national node) and its children.

        Raises ``AccessDenied``, :class:`CampaignNotFound`, :class:`GeographicUnitNotFound`,
        :class:`CampaignNotStarted` or :class:`MetricsUnavailable`.
        """
        view, _ = self._view(principal, campaign_id, unit_id, filters or MetricsFilters())
        return view

    def export_csv(
        self,
        principal: Principal,
        campaign_id: UUID,
        unit_id: str | None = None,
        filters: MetricsFilters | None = None,
    ) -> str:
        """The displayed Campaign_Metrics as CSV, limited to the units the user may view (3.16)."""
        view, keys = self._view(principal, campaign_id, unit_id, filters or MetricsFilters())
        return metrics_csv(view, keys)

    def sla_breaches(
        self,
        principal: Principal,
        campaign_id: UUID,
        unit_id: str | None = None,
        filters: MetricsFilters | None = None,
        limit: int = DEFAULT_BREACH_LIMIT,
    ) -> list[SlaBreach]:
        """Open Campaign Incidents marked with an SLA_Breach below the unit (8.6)."""
        if not 1 <= limit <= MAX_BREACH_LIMIT:
            raise ValueError(f"limit must be 1 to {MAX_BREACH_LIMIT}")
        filters = filters or MetricsFilters()
        self._access.require(principal, PERMISSION, ResourceRef(RECORD_TYPE, f"{campaign_id}/sla-breaches"))
        own = principal.authority_filter(PERMISSION)
        now = self._access.audit.clock.now()
        with self._factory() as session:
            connection = session.connection()
            campaign = self._campaign(connection, campaign_id)
            unit = self._unit(connection, unit_id)
            jurisdiction = None if own is None else self._jurisdiction(connection, own)
            rows = connection.execute(
                breach_list(bool(filters.road_classes)),
                {
                    **_params(filters),
                    "campaign_id": campaign_id,
                    "unit_id": unit.id,
                    "jurisdiction": None if jurisdiction is None else sorted(jurisdiction),
                    "own_authorities": None if own is None else sorted(own),
                    "limit": limit,
                },
            ).all()
        as_of = min(now, campaign.ends_at) if campaign.status == CampaignStatus.CLOSED.value else now
        return [
            SlaBreach(
                incident_id=r.incident_id,
                reference_number=r.reference_number,
                authority_id=r.authority_id,
                authority_name=r.authority_name,
                severity=None if r.severity is None else Severity(r.severity),
                settlement_area_id=r.settlement_area_id,
                settlement_area_name=r.settlement_area_name,
                municipality_id=r.municipality_id,
                municipality_name=r.municipality_name,
                repair_due_at=to_sast(r.repair_due_at),
                hours_beyond_sla=max(
                    Decimal(0), Decimal(str(round((as_of - r.repair_due_at).total_seconds() / 3600, 1)))
                ),
            )
            for r in rows
        ]

    # -- assembly --------------------------------------------------------------------------------

    def _view(
        self, principal: Principal, campaign_id: UUID, unit_id: str | None, filters: MetricsFilters
    ) -> tuple[CampaignMetricsView, tuple[TargetKey, ...]]:
        resource = ResourceRef(RECORD_TYPE, f"{campaign_id}/{unit_id or 'national'}")
        self._access.require(principal, PERMISSION, resource)
        own = principal.authority_filter(PERMISSION)
        with self._factory() as session:
            connection = session.connection()
            campaign = self._campaign(connection, campaign_id)
            if campaign.status == CampaignStatus.SCHEDULED.value:
                raise CampaignNotStarted(f"Campaign {campaign_id} has not started; it has no Campaign_Metrics yet")
            if campaign.built_status != campaign.status or campaign.refreshed_at is None:
                raise MetricsUnavailable(
                    f"The Campaign_Metrics of Campaign {campaign_id} are unavailable at the moment; retry the selection"
                )
            layout = _layout(connection, self._unit(connection, unit_id))
            units = layout.units()
            visible = self._visible(connection, own, units)
            groups = [_Group(u.id, u.id) for u in {u.id: u for u in units}.values() if u.id in visible]
            if layout.selected.id in visible:
                groups += layout.district_areas
            targets = self._targets(connection, campaign_id)
            keys = target_keys([key for unit_targets in targets.values() for key in unit_targets])
            medians = sorted({k.severity for k in keys if k.severity is not None}, key=list(Severity).index)
            read = self._read(connection, campaign_id, groups, filters, medians)
            national_view = own is None and layout.selected.level is GeographicLevel.NATIONAL
            unlocated = self._unlocated(connection, campaign_id, filters) if national_view else None
            names = self._names(connection, units)
        if layout.selected.id not in visible:
            self._access.record_denial(principal, PERMISSION, resource, DenialReason.OUTSIDE_AUTHORITY_SCOPE)

        def view_of(unit: _Unit, children: tuple[UnitView, ...] = ()) -> UnitView:
            parent = unit.shown_under
            base = UnitView(
                key=unit.id,
                geographic_unit_id=unit.id,
                name=unit.name,
                level=unit.level,
                municipality_type=unit.municipality_type,
                settlement_area=unit.settlement_area,
                parent_id=parent,
                parent_name=names.get(parent) if parent else None,
                children=children,
            )
            if unit.id not in visible:
                return base.model_copy(update={"access_limited": True})
            metrics, results = self._unit_metrics(unit.id, read, keys, targets)
            return base.model_copy(update={"metrics": metrics, "targets": results})

        groups_view: list[UnitGroup] = []
        for name, members in layout.groups:
            shown = []
            for member in members:
                locals_ = tuple(view_of(u) for u in layout.locals_by_district.get(member.id, ()))
                shown.append(view_of(member, locals_))
            groups_view.append(UnitGroup(name=name, units=tuple(shown)))
        if layout.district_areas and layout.selected.id in visible:
            area_views = []
            for group in layout.district_areas:
                assert group.area is not None
                metrics, results = self._unit_metrics(group.key, read, keys, {})
                area_views.append(
                    UnitView(
                        key=group.key,
                        geographic_unit_id=None,
                        name=f"{layout.selected.name} {group.area.value}",
                        level=GeographicLevel.SETTLEMENT_AREA,
                        settlement_area=group.area,
                        parent_id=layout.selected.id,
                        parent_name=layout.selected.name,
                        metrics=metrics,
                        targets=results,
                    )
                )
            groups_view.append(UnitGroup(name=GeographicLevel.SETTLEMENT_AREA.value, units=tuple(area_views)))

        unlocated_view = None
        if unlocated is not None:
            metrics = unit_metrics(unlocated)
            unlocated_view = UnitView(
                key=UNLOCATED,
                geographic_unit_id=None,
                name="Unlocated",
                level=None,
                parent_id=layout.selected.id,
                parent_name=layout.selected.name,
                metrics=metrics,
                targets=tuple(target_result(k, None, target_actual(k, metrics, {})) for k in keys),
            )
        view = CampaignMetricsView(
            campaign_id=campaign.id,
            campaign_name=campaign.name,
            campaign_status=CampaignStatus(campaign.status),
            last_updated=to_sast(campaign.refreshed_at),
            filters=filters,
            filters_applied=filters.describe(),
            unit=view_of(layout.selected),
            path=tuple(view_of(u) for u in layout.path),
            groups=tuple(groups_view),
            unlocated=unlocated_view,
            legend=backlog_legend(),
        )
        if any(u.access_limited for u in view.displayed()):
            view = view.model_copy(update={"access_message": ACCESS_LIMITED_MESSAGE})
        return view, keys

    @staticmethod
    def _unit_metrics(
        key: str, read: _Metrics, keys: Sequence[TargetKey], targets: Mapping[str, Mapping[TargetKey, Decimal]]
    ) -> tuple[UnitMetrics, tuple[TargetResult, ...]]:
        total, unsplit = read.budget.get(key, (Decimal(0), Decimal(0)))
        metrics = unit_metrics(
            read.sums.get(key, {}), budget_allocation=total, budget_unsplit=unsplit, paved_km=read.paved.get(key)
        )
        own = targets.get(key, {})
        medians = read.medians.get(key, {})
        results = tuple(target_result(k, own.get(k), target_actual(k, metrics, medians)) for k in keys)
        return metrics, results

    # -- reads -----------------------------------------------------------------------------------

    @staticmethod
    def _campaign(connection: Connection, campaign_id: UUID) -> Any:
        row = connection.execute(_CAMPAIGN, {"campaign_id": campaign_id}).one_or_none()
        if row is None:
            raise CampaignNotFound(f"No Campaign has identifier {campaign_id}")
        return row

    @staticmethod
    def _unit(connection: Connection, unit_id: str | None) -> _Unit:
        if unit_id is None:
            unit_id = connection.execute(_NATIONAL).scalar_one_or_none()
            if unit_id is None:
                raise GeographicUnitNotFound("The Geographic_Hierarchy has no national node")
        row = connection.execute(_UNIT, {"id": unit_id}).one_or_none()
        if row is None:
            raise GeographicUnitNotFound(f"No Geographic_Unit has identifier {unit_id}")
        return _Unit.of(row)

    @staticmethod
    def _jurisdiction(connection: Connection, authorities: Iterable[str]) -> frozenset[str]:
        rows = connection.execute(_JURISDICTION, {"authorities": sorted(authorities)}).scalars()
        return frozenset(rows)

    def _visible(self, connection: Connection, own: frozenset[str] | None, units: Sequence[_Unit]) -> set[str]:
        """Units the user may see: all with a national view; otherwise National, Provinces and
        units at or below one of the user's Authority jurisdictions (3.15)."""
        ids = {u.id for u in units}
        if own is None:
            return ids
        always = {u.id for u in units if u.level in (GeographicLevel.NATIONAL, GeographicLevel.PROVINCE)}
        jurisdiction = self._jurisdiction(connection, own)
        if not jurisdiction:
            return always
        within = connection.execute(_WITHIN, {"jurisdiction": sorted(jurisdiction), "ids": sorted(ids)}).scalars()
        return always | set(within)

    @staticmethod
    def _targets(connection: Connection, campaign_id: UUID) -> dict[str, dict[TargetKey, Decimal]]:
        found: dict[str, dict[TargetKey, Decimal]] = defaultdict(dict)
        for row in connection.execute(_TARGETS, {"campaign_id": campaign_id}):
            key = TargetKey(CampaignTargetMeasure(row.measure), None if row.severity is None else Severity(row.severity))
            found[row.geographic_unit_id][key] = row.value
        return dict(found)

    @staticmethod
    def _names(connection: Connection, units: Sequence[_Unit]) -> dict[str, str]:
        ids = {u.id for u in units} | {u.shown_under for u in units if u.shown_under}
        return {r.id: r.name for r in connection.execute(_UNITS, {"ids": sorted(ids)})}

    @staticmethod
    def _read(
        connection: Connection,
        campaign_id: UUID,
        groups: Sequence[_Group],
        filters: MetricsFilters,
        median_severities: Sequence[Severity],
    ) -> _Metrics:
        if not groups:
            return _Metrics({}, {}, {}, {})
        road_class = bool(filters.road_classes)
        if filters.is_empty:
            leaf = STORED_LEAF
        elif filters.needs_facts:
            leaf = fact_leaf(road_class)
        else:
            leaf = FILTERED_LEAF
        params = {**_params(filters), **_group_params(groups), "campaign_id": campaign_id}
        sums: dict[str, dict[DashboardMetric, Decimal]] = defaultdict(dict)
        for row in connection.execute(rollup(leaf), params):
            sums[row.key][DashboardMetric(row.metric)] = row.value
        budget = {r.key: (r.total, r.unsplit) for r in connection.execute(_BUDGET_ROLLUP, params)}
        paved = {r.key: r.paved_km for r in connection.execute(_ROAD_LENGTH_ROLLUP, params)}
        medians: dict[str, dict[Severity, Decimal | None]] = defaultdict(dict)
        if median_severities:
            rows = connection.execute(
                median_rollup(road_class), {**params, "median_severities": [s.value for s in median_severities]}
            )
            for row in rows:
                medians[row.key][Severity(row.severity)] = Decimal(str(row.hours))
        return _Metrics(dict(sums), budget, paved, dict(medians))

    @staticmethod
    def _unlocated(connection: Connection, campaign_id: UUID, filters: MetricsFilters) -> dict[DashboardMetric, Decimal]:
        sql = STORED_UNLOCATED if filters.is_empty else fact_unlocated(bool(filters.road_classes))
        rows = connection.execute(text(sql), {**_params(filters), "campaign_id": campaign_id})
        return {DashboardMetric(r.metric): r.value for r in rows}


def unit_targets(
    connection: Connection, campaign_id: UUID, unit_ids: Iterable[str]
) -> dict[str, tuple[TargetResult, ...]]:
    """Target, actual and variance of each target set on one of ``unit_ids``, unfiltered and
    computed exactly as the Campaign_Dashboard shows them for that unit (3.10).

    Units without a target are left out. The caller checks that the read tables are built.
    """
    targets = CampaignMetricsService._targets(connection, campaign_id)
    wanted = {unit_id: targets[unit_id] for unit_id in dict.fromkeys(unit_ids) if unit_id in targets}
    if not wanted:
        return {}
    keys = target_keys([key for own in wanted.values() for key in own])
    medians = sorted({k.severity for k in keys if k.severity is not None}, key=list(Severity).index)
    groups = [_Group(unit_id, unit_id) for unit_id in wanted]
    read = CampaignMetricsService._read(connection, campaign_id, groups, MetricsFilters(), medians)
    return {
        unit_id: CampaignMetricsService._unit_metrics(unit_id, read, target_keys(own), wanted)[1]
        for unit_id, own in wanted.items()
    }


__all__ = [
    "ACCESS_LIMITED_MESSAGE",
    "DEFAULT_BREACH_LIMIT",
    "MAX_BREACH_LIMIT",
    "PERMISSION",
    "CampaignMetricsError",
    "CampaignMetricsService",
    "CampaignNotFound",
    "CampaignNotStarted",
    "GeographicUnitNotFound",
    "MetricsUnavailable",
    "unit_targets",
]
