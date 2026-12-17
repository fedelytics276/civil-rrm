"""Reads behind ``GET /authorities/{id}/dashboard``: the Authority_Dashboard (Requirements 8.6,
11.6, 15.1-15.6).

:class:`AuthorityDashboardService` reads the operational tables of one Authority directly
(Incidents, Work_Orders, ``spend_line``, ``budget_allocation``, ``warranty``, ``inspection``) and,
for Campaign targets and rank, the Campaign read tables. Nothing is cached, so every committed
Incident status change, Work_Order closure and Budget_Allocation change is shown on the next
request (15.4); ``last_updated`` is the time of the read.

**Period (15.1).** One financial year of the Authority, the current one by default: 1 April to
31 March for SANRAL and provincial roads departments, 1 July to 30 June for municipalities
(``authority.financial_year_start_month``, 12.4), named by the calendar year it starts in.

**Definitions.**

* *Open Incidents per Severity*: the Authority's Incidents with status received, verified,
  assigned or scheduled now, per Severity. Current state, whichever period is displayed.
* *Repair*: an Incident on a Work_Order of the Authority closed in the period. Closing a
  Work_Order is what sets its Incidents to "repaired" (10.7), so each repair is one Incident
  set to "repaired" in the period; an Incident repaired again after a failed inspection counts
  once per repair.
* *Median repair time* per Severity: hours from the Incident's verification to the Work_Order
  closure, over the period's repairs (15.1).
* *SLA compliance rate*: repairs done within the repair SLA of the Incident's Severity, as a
  percentage of the period's repairs. A repair is outside the SLA when the Incident carries an
  SLA_Breach (8.5) whose repair deadline is before the closure.
* *Spend*: the repair costs the Finance_Module recorded for the Authority and the financial year
  (``spend_line``, 12.4); *Budget_Allocation*: the Authority's allocation for that year (12.1).
* *Average cost per repair*: Spend divided by the number of repairs (15.1).
* *Contractors (15.2)*: each in-house team or Contractor that received at least one Work_Order
  from the Authority in the period (created in it), with its repairs, median repair time,
  average cost per repair (its Spend over its repairs) and the warranty failure rate of 11.8 for
  the Authority's repairs whose Warranty_Period started in the period.
* *Campaigns (15.3)*: each active Campaign the Authority participates in: every Campaign target
  set on the Authority's jurisdiction or a Geographic_Unit below it, with the actual value and
  variance as on the Campaign_Dashboard, and the Authority's rank among the participating
  Authorities by the SLA compliance rate of their located Campaign Incidents (3.7). Rank 1 is the
  highest rate; equal rates share a rank and Authorities with "no data" are not ranked.
* *SLA breach list (8.6)*: the Authority's open Incidents marked with an SLA_Breach, most overdue
  first; an Incident leaves the list when it is repaired.
* *Inspection overdue (11.6)*: the Authority's inspections still pending after the overdue mark.

**"No data" (15.6).** A count with no qualifying Incidents or Work_Orders, and any value derived
from it, is "no data" instead of zero: open Incidents of a Severity, repairs, medians, SLA
compliance rate, Spend (no closed Work_Order recorded in the year), Spend as a percentage of
Budget_Allocation, cost per repair and warranty failure rate. A missing Budget_Allocation is also
"no data".

**Access (15.5).** ``authority_dashboard:read`` for the requested Authority: Roads_Managers for
their own Authority; War_Room_Operators, Auditors and Platform_Administrators for any. Any other
request is denied before anything about the Authority is read, with no content, and recorded in
the Audit_Log.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any
from uuid import UUID

from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.clock import SAST, to_sast
from roadfix_common.domain import (
    OPEN_INCIDENT_STATUSES,
    AuthorityType,
    CampaignStatus,
    CampaignTargetMeasure,
    DashboardMetric,
    DomainModel,
    GeographicLevel,
    IncidentStatus,
    InspectionStatus,
    ReworkCause,
    Severity,
    WorkOrderStatus,
)
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_dashboard_aggregation.drilldown import NO_DATA, NoData, NoTarget, percent
from roadfix_dashboard_aggregation.metrics import METRIC_SQL
from roadfix_dashboard_aggregation.metrics_service import unit_targets

PERMISSION = Permission.AUTHORITY_DASHBOARD_READ
RECORD_TYPE = "authority_dashboard"
DEFAULT_LIST_LIMIT = 200
MAX_LIST_LIMIT = 1000
MIN_FINANCIAL_YEAR = 2000
MAX_FINANCIAL_YEAR = 2100
FINANCIAL_YEAR_START_MONTHS = (4, 7)

_CENT = Decimal("0.01")
_ONE_PLACE = Decimal("0.1")


class AuthorityNotFound(LookupError):
    pass


# --- SQL ------------------------------------------------------------------------------------


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Any) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in sorted(values))})"


_OPEN = _in("i.status", OPEN_INCIDENT_STATUSES)
_CLOSED_WO = _literal(WorkOrderStatus.CLOSED.value)
_HOURS = "GREATEST(extract(epoch FROM r.closed_at - r.verified_at), 0) / 3600"
_FIRST_REPORT = """LEFT JOIN LATERAL (
        SELECT p.reference_number FROM report p WHERE p.incident_id = {incident}
        ORDER BY p.submitted_at, p.id LIMIT 1
    ) rep ON true"""

_AUTHORITY = text(
    "SELECT id, name, authority_type, geographic_unit_id, financial_year_start_month FROM authority WHERE id = :authority_id"
)
_AUTHORITIES = text(
    "SELECT id, name, authority_type FROM authority"
    " WHERE CAST(:authorities AS text[]) IS NULL OR id = ANY(CAST(:authorities AS text[])) ORDER BY name, id"
)
_OPEN_COUNTS = text(
    f"SELECT i.severity, count(*) AS n FROM incident i WHERE i.authority_id = :authority_id AND {_OPEN}"
    " GROUP BY i.severity"
)
_REPAIRS = f"""
    WITH r AS (
        SELECT wo.contractor_id, wo.closed_at, i.severity, i.verified_at, i.sla_breach_repair_due_at
        FROM work_order wo
        JOIN work_order_line l ON l.work_order_id = wo.id
        JOIN incident i ON i.id = l.incident_id
        WHERE wo.authority_id = :authority_id AND wo.status = {_CLOSED_WO}
          AND wo.closed_at >= :period_start AND wo.closed_at < :period_end
    )
"""
_REPAIR_TOTALS = text(
    _REPAIRS + "SELECT count(*) AS repairs, count(*) FILTER (WHERE r.sla_breach_repair_due_at IS NULL"
    " OR r.closed_at <= r.sla_breach_repair_due_at) AS within_sla FROM r"
)
_SEVERITY_MEDIANS = text(
    _REPAIRS + f"SELECT r.severity, percentile_cont(0.5) WITHIN GROUP (ORDER BY {_HOURS}) AS hours FROM r"
    " WHERE r.verified_at IS NOT NULL AND r.severity IS NOT NULL GROUP BY r.severity"
)
_CONTRACTOR_REPAIRS = text(
    _REPAIRS + f"SELECT r.contractor_id, count(*) AS repairs,"
    f" percentile_cont(0.5) WITHIN GROUP (ORDER BY {_HOURS}) FILTER (WHERE r.verified_at IS NOT NULL) AS hours"
    " FROM r GROUP BY r.contractor_id"
)
_CONTRACTORS = text(
    "SELECT c.id, c.name, c.is_in_house, count(*) AS work_orders FROM work_order wo"
    " JOIN contractor c ON c.id = wo.contractor_id"
    " WHERE wo.authority_id = :authority_id AND wo.created_at >= :period_start AND wo.created_at < :period_end"
    " GROUP BY c.id, c.name, c.is_in_house ORDER BY c.name, c.id"
)
_SPEND = text(
    "SELECT sl.contractor_id, sum(sl.repair_cost) AS spend, count(*) AS lines FROM spend_line sl"
    " WHERE sl.authority_id = :authority_id AND sl.financial_year = :financial_year GROUP BY sl.contractor_id"
)
_BUDGET = text(
    "SELECT amount FROM budget_allocation WHERE authority_id = :authority_id AND financial_year = :financial_year"
)
_WARRANTY = text(
    f"""
    SELECT w.contractor_id, count(*) AS repairs,
           count(*) FILTER (WHERE EXISTS (
               SELECT 1 FROM rework_assignment ra JOIN incident n ON n.id = ra.incident_id
               WHERE ra.warranty_id = w.id AND ra.cause = {_literal(ReworkCause.WARRANTY_CLAIM.value)}
                 AND n.status <> {_literal(IncidentStatus.REJECTED.value)})) AS failed
    FROM warranty w
    WHERE w.authority_id = :authority_id AND w.starts_on BETWEEN :first_day AND :last_day
    GROUP BY w.contractor_id
    """
)
_BREACH_WHERE = f"i.authority_id = :authority_id AND i.sla_breach_marked_at IS NOT NULL AND {_OPEN}"
_BREACH_COUNT = text(f"SELECT count(*) FROM incident i WHERE {_BREACH_WHERE}")
_BREACHES = text(
    f"""
    SELECT i.id AS incident_id, COALESCE(rep.reference_number, CAST(i.id AS text)) AS reference_number,
           i.authority_id, a.name AS authority_name, i.severity, i.settlement_area_id,
           sa.name AS settlement_area_name, i.municipality_id, mu.name AS municipality_name,
           i.sla_breach_repair_due_at AS repair_due_at
    FROM incident i
    JOIN authority a ON a.id = i.authority_id
    LEFT JOIN geographic_unit sa ON sa.id = i.settlement_area_id
    LEFT JOIN geographic_unit mu ON mu.id = i.municipality_id
    {_FIRST_REPORT.format(incident="i.id")}
    WHERE {_BREACH_WHERE}
    ORDER BY i.sla_breach_repair_due_at, i.id
    LIMIT :limit
    """
)
_OVERDUE_WHERE = (
    f"ins.authority_id = :authority_id AND ins.status = {_literal(InspectionStatus.PENDING.value)}"
    " AND ins.overdue_marked_at IS NOT NULL"
)
_OVERDUE_COUNT = text(f"SELECT count(*) FROM inspection ins WHERE {_OVERDUE_WHERE}")
_OVERDUE = text(
    f"""
    SELECT ins.id AS inspection_id, ins.incident_id,
           COALESCE(rep.reference_number, CAST(ins.incident_id AS text)) AS reference_number,
           ins.work_order_id, ins.contractor_id, c.name AS contractor_name, ins.severity,
           ins.work_order_closed_at, ins.due_at, ins.overdue_marked_at
    FROM inspection ins
    JOIN contractor c ON c.id = ins.contractor_id
    {_FIRST_REPORT.format(incident="ins.incident_id")}
    WHERE {_OVERDUE_WHERE}
    ORDER BY ins.due_at, ins.id
    LIMIT :limit
    """
)
_CAMPAIGNS = text(
    f"""
    SELECT c.id, c.name, c.start_date, c.end_date, c.status, s.campaign_status AS built_status, s.refreshed_at
    FROM campaign c
    JOIN campaign_participant p ON p.campaign_id = c.id AND p.authority_id = :authority_id
    LEFT JOIN dashboard_campaign_state s ON s.campaign_id = c.id
    WHERE c.status = {_literal(CampaignStatus.ACTIVE.value)}
    ORDER BY c.start_date DESC, c.name, c.id
    """
)
_PARTICIPANT_SLA = text(
    f"""
    SELECT p.authority_id,
           {METRIC_SQL[DashboardMetric.REPAIRED_WITHIN_SLA]} AS within_sla,
           {METRIC_SQL[DashboardMetric.SLA_DIVISOR]} AS divisor
    FROM campaign_participant p
    LEFT JOIN dashboard_incident_fact f ON f.campaign_id = p.campaign_id AND f.authority_id = p.authority_id
         AND f.settlement_area_id IS NOT NULL
    WHERE p.campaign_id = :campaign_id
    GROUP BY p.authority_id
    """
)
"""SLA compliance rate parts of each participant over its located Campaign Incidents (3.7).

``METRIC_SQL`` counts ``f.repaired_within_sla`` and ``f`` repaired or breached; for a participant
without Campaign Incidents the outer-joined NULL row matches neither, so both are 0."""
_UNITS_BELOW = text(
    "SELECT g.id, g.name, g.level FROM geographic_closure gc JOIN geographic_unit g ON g.id = gc.descendant_id"
    " WHERE gc.ancestor_id = :unit_id AND g.id IN (SELECT geographic_unit_id FROM campaign_target"
    " WHERE campaign_id = :campaign_id) ORDER BY gc.depth, g.name, g.id"
)


# --- Response models ------------------------------------------------------------------------


class FinancialYearView(DomainModel):
    start_year: int
    """Calendar year the financial year starts in; the ``financial_year`` query value."""
    label: str
    """``2026/27``."""
    starts_on: date
    ends_on: date
    """Last day, inclusive."""


class AuthorityOption(DomainModel):
    """An Authority whose dashboard the caller may open."""

    authority_id: str
    name: str
    authority_type: AuthorityType


class ContractorPerformance(DomainModel):
    """One row of the Contractor table (15.2)."""

    contractor_id: UUID
    name: str
    is_in_house: bool
    work_orders_received: int
    """Work_Orders the Authority created for it in the period (at least 1)."""
    repairs: int | NoData
    median_repair_hours: Decimal | NoData
    warranty_failure_rate: Decimal | NoData
    """Requirement 11.8, over the Authority's repairs whose Warranty_Period started in the period."""
    spend: Decimal | NoData
    cost_per_repair: Decimal | NoData


class AuthorityTarget(DomainModel):
    """A Campaign target on a Geographic_Unit of the Authority, with actual and variance (15.3)."""

    geographic_unit_id: str
    geographic_unit_name: str
    level: GeographicLevel
    measure: CampaignTargetMeasure
    severity: Severity | None
    target: Decimal | NoTarget
    actual: Decimal | NoData
    variance: Decimal | NoTarget | NoData
    variance_percent: Decimal | NoTarget | NoData


class CampaignStanding(DomainModel):
    """An active Campaign the Authority participates in (15.3)."""

    campaign_id: UUID
    campaign_name: str
    start_date: date
    end_date: date
    metrics_available: bool
    """False while the Campaign read tables are being built: targets and rank follow on retry."""
    last_updated: datetime | None
    sla_compliance_rate: Decimal | NoData
    """The Authority's own rate over its located Campaign Incidents."""
    rank: int | None
    """1 is the highest rate; ``None`` when the Authority's rate is "no data"."""
    ranked_participants: int
    """Participants with a rate, so with a rank."""
    participants: int
    targets: tuple[AuthorityTarget, ...] = ()


class AuthoritySlaBreach(DomainModel):
    """One row of the Authority's SLA breach list (8.6)."""

    incident_id: UUID
    reference_number: str
    authority_id: str
    authority_name: str
    severity: Severity | None
    settlement_area_id: str | None
    settlement_area_name: str | None
    municipality_id: str | None
    municipality_name: str | None
    repair_due_at: datetime
    hours_beyond_sla: Decimal


class OverdueInspection(DomainModel):
    """An Incident marked "inspection overdue" (11.6)."""

    inspection_id: UUID
    incident_id: UUID
    reference_number: str
    work_order_id: UUID
    contractor_id: UUID
    contractor_name: str
    severity: Severity | None
    work_order_closed_at: datetime
    due_at: datetime
    overdue_marked_at: datetime


class AuthorityDashboardView(DomainModel):
    """The response of ``GET /authorities/{id}/dashboard`` (15.1-15.3, 8.6, 11.6)."""

    authority_id: str
    authority_name: str
    authority_type: AuthorityType
    financial_year: FinancialYearView
    current_financial_year: int
    """Start year of the Authority's current financial year (the default)."""
    last_updated: datetime
    """Every change committed before this SAST time is included (15.4)."""
    open_incidents: dict[Severity, int | NoData]
    open_incidents_total: int
    """Open Incidents including any not yet graded."""
    repairs: int | NoData
    """Incidents set to "repaired" in the period."""
    median_repair_hours: dict[Severity, Decimal | NoData]
    repairs_within_sla: int
    sla_compliance_rate: Decimal | NoData
    budget_allocation: Decimal | NoData
    spend: Decimal | NoData
    spend_percent_of_budget: Decimal | NoData
    cost_per_repair: Decimal | NoData
    contractors: tuple[ContractorPerformance, ...]
    campaigns: tuple[CampaignStanding, ...]
    sla_breaches: tuple[AuthoritySlaBreach, ...]
    sla_breach_count: int
    """All open breached Incidents; ``sla_breaches`` holds at most the requested limit."""
    inspections_overdue: tuple[OverdueInspection, ...]
    inspections_overdue_count: int


# --- Pure helpers ---------------------------------------------------------------------------


def financial_year_view(start_year: int, start_month: int) -> FinancialYearView:
    """The financial year starting on 1 ``start_month`` ``start_year`` (12.4)."""
    if start_month not in FINANCIAL_YEAR_START_MONTHS:
        raise ValueError(f"A financial year starts in April (4) or July (7), not month {start_month}")
    starts_on = date(start_year, start_month, 1)
    ends_on = date(start_year + 1, start_month, 1) - timedelta(days=1)
    return FinancialYearView(
        start_year=start_year, label=f"{start_year}/{(start_year + 1) % 100:02d}", starts_on=starts_on, ends_on=ends_on
    )


def current_financial_year(today: date, start_month: int) -> int:
    """Start year of the financial year containing the SAST date ``today``."""
    return today.year if today.month >= start_month else today.year - 1


def count_or_no_data(value: int) -> int | NoData:
    """A count with no qualifying Incidents or Work_Orders is "no data" (15.6)."""
    return NO_DATA if value == 0 else value


def ratio(numerator: Decimal, divisor: int) -> Decimal | NoData:
    """``numerator / divisor`` in Rand to the cent; "no data" for a zero divisor."""
    if divisor == 0:
        return NO_DATA
    return (Decimal(numerator) / divisor).quantize(_CENT, rounding=ROUND_HALF_UP)


def hours(value: Any) -> Decimal | NoData:
    if value is None:
        return NO_DATA
    return Decimal(str(value)).quantize(_ONE_PLACE, rounding=ROUND_HALF_UP)


def competition_ranks(rates: Mapping[str, tuple[int, int]]) -> dict[str, int]:
    """Rank Authorities by ``within / divisor``, highest first; equal rates share a rank.

    Authorities with a zero divisor have no rate and are not ranked. Rates are compared
    exactly, not as rounded percentages.
    """
    exact = {key: Fraction(within, divisor) for key, (within, divisor) in rates.items() if divisor > 0}
    return {key: 1 + sum(1 for other in exact.values() if other > rate) for key, rate in exact.items()}


# --- Service --------------------------------------------------------------------------------


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=SAST)


class AuthorityDashboardService:
    """The Authority_Dashboard of one Authority and the Authorities a caller may open."""

    def __init__(self, factory: sessionmaker[Session], access: AccessControl) -> None:
        self._factory = factory
        self._access = access

    def authorities(self, principal: Principal) -> list[AuthorityOption]:
        """Authorities whose dashboard ``principal`` may open: its own, or all with a national view."""
        self._access.require(principal, PERMISSION, ResourceRef(RECORD_TYPE, "authorities"))
        own = principal.authority_filter(PERMISSION)
        with self._factory() as session:
            rows = session.execute(_AUTHORITIES, {"authorities": None if own is None else sorted(own)}).all()
        return [AuthorityOption(authority_id=r.id, name=r.name, authority_type=AuthorityType(r.authority_type)) for r in rows]

    def dashboard(
        self,
        principal: Principal,
        authority_id: str,
        financial_year: int | None = None,
        limit: int = DEFAULT_LIST_LIMIT,
    ) -> AuthorityDashboardView:
        """The Authority_Dashboard of ``authority_id`` for a financial year (default: the current one).

        Raises ``AccessDenied`` (15.5), :class:`AuthorityNotFound` or ``ValueError`` (year or limit
        out of range).
        """
        if not 1 <= limit <= MAX_LIST_LIMIT:
            raise ValueError(f"limit must be 1 to {MAX_LIST_LIMIT}")
        if financial_year is not None and not MIN_FINANCIAL_YEAR <= financial_year <= MAX_FINANCIAL_YEAR:
            raise ValueError(f"financial_year must be {MIN_FINANCIAL_YEAR} to {MAX_FINANCIAL_YEAR}")
        # Authorise before reading anything about the Authority, so a denied caller learns
        # nothing, not even whether the Authority exists (15.5, 17.7).
        resource = ResourceRef(RECORD_TYPE, authority_id, ResourceScope(authority_id=authority_id))
        self._access.authorize(principal, PERMISSION, resource)
        now = self._access.audit.clock.now()
        with self._factory() as session:
            connection = session.connection()
            authority = connection.execute(_AUTHORITY, {"authority_id": authority_id}).one_or_none()
            if authority is None:
                raise AuthorityNotFound(f"No Authority has identifier {authority_id}")
            current = current_financial_year(now.date(), authority.financial_year_start_month)
            year = financial_year_view(
                current if financial_year is None else financial_year, authority.financial_year_start_month
            )
            params = {
                "authority_id": authority_id,
                "financial_year": year.start_year,
                "period_start": _start_of(year.starts_on),
                "period_end": _start_of(year.ends_on + timedelta(days=1)),
                "first_day": year.starts_on,
                "last_day": year.ends_on,
                "limit": limit,
            }
            view = self._read(connection, authority, year, current, params, now)
        return view

    # -- reads -----------------------------------------------------------------------------------

    def _read(
        self,
        connection: Connection,
        authority: Any,
        year: FinancialYearView,
        current: int,
        params: dict[str, Any],
        now: datetime,
    ) -> AuthorityDashboardView:
        open_rows = {r.severity: r.n for r in connection.execute(_OPEN_COUNTS, params)}
        totals = connection.execute(_REPAIR_TOTALS, params).one()
        medians = {Severity(r.severity): r.hours for r in connection.execute(_SEVERITY_MEDIANS, params)}
        spend_rows = {r.contractor_id: (r.spend, r.lines) for r in connection.execute(_SPEND, params)}
        budget = connection.execute(_BUDGET, params).scalar_one_or_none()

        spend_lines = sum(lines for _, lines in spend_rows.values())
        spend: Decimal | NoData = (
            NO_DATA if spend_lines == 0 else sum((s for s, _ in spend_rows.values()), Decimal(0)).quantize(_CENT)
        )
        budget_value: Decimal | NoData = NO_DATA if budget is None else Decimal(budget).quantize(_CENT)
        spend_percent: Decimal | NoData = (
            percent(spend, budget_value)
            if isinstance(spend, Decimal) and isinstance(budget_value, Decimal)
            else NO_DATA
        )
        return AuthorityDashboardView(
            authority_id=authority.id,
            authority_name=authority.name,
            authority_type=AuthorityType(authority.authority_type),
            financial_year=year,
            current_financial_year=current,
            last_updated=to_sast(now),
            open_incidents={s: count_or_no_data(open_rows.get(s.value, 0)) for s in Severity},
            open_incidents_total=sum(open_rows.values()),
            repairs=count_or_no_data(totals.repairs),
            median_repair_hours={s: hours(medians.get(s)) for s in Severity},
            repairs_within_sla=totals.within_sla,
            sla_compliance_rate=percent(totals.within_sla, totals.repairs),
            budget_allocation=budget_value,
            spend=spend,
            spend_percent_of_budget=spend_percent,
            cost_per_repair=ratio(spend, totals.repairs) if isinstance(spend, Decimal) else NO_DATA,
            contractors=self._contractors(connection, params, spend_rows),
            campaigns=self._campaigns(connection, authority),
            sla_breaches=self._breaches(connection, params, now),
            sla_breach_count=connection.execute(_BREACH_COUNT, params).scalar_one(),
            inspections_overdue=self._overdue(connection, params),
            inspections_overdue_count=connection.execute(_OVERDUE_COUNT, params).scalar_one(),
        )

    @staticmethod
    def _contractors(
        connection: Connection, params: dict[str, Any], spend_rows: Mapping[UUID, tuple[Decimal, int]]
    ) -> tuple[ContractorPerformance, ...]:
        repairs = {r.contractor_id: (r.repairs, r.hours) for r in connection.execute(_CONTRACTOR_REPAIRS, params)}
        warranty = {r.contractor_id: (r.failed, r.repairs) for r in connection.execute(_WARRANTY, params)}
        rows = []
        for c in connection.execute(_CONTRACTORS, params):
            count, median = repairs.get(c.id, (0, None))
            contractor_spend, lines = spend_rows.get(c.id, (Decimal(0), 0))
            failed, warranted = warranty.get(c.id, (0, 0))
            spend: Decimal | NoData = NO_DATA if lines == 0 else Decimal(contractor_spend).quantize(_CENT)
            rows.append(
                ContractorPerformance(
                    contractor_id=c.id,
                    name=c.name,
                    is_in_house=c.is_in_house,
                    work_orders_received=c.work_orders,
                    repairs=count_or_no_data(count),
                    median_repair_hours=hours(median),
                    warranty_failure_rate=percent(failed, warranted),
                    spend=spend,
                    cost_per_repair=ratio(spend, count) if isinstance(spend, Decimal) else NO_DATA,
                )
            )
        return tuple(rows)

    @staticmethod
    def _campaigns(connection: Connection, authority: Any) -> tuple[CampaignStanding, ...]:
        standings = []
        for c in connection.execute(_CAMPAIGNS, {"authority_id": authority.id}).all():
            parts = {
                r.authority_id: (r.within_sla, r.divisor)
                for r in connection.execute(_PARTICIPANT_SLA, {"campaign_id": c.id})
            }
            available = c.built_status == c.status and c.refreshed_at is not None
            base = {
                "campaign_id": c.id,
                "campaign_name": c.name,
                "start_date": c.start_date,
                "end_date": c.end_date,
                "participants": len(parts),
            }
            if not available:
                standings.append(
                    CampaignStanding(
                        **base,
                        metrics_available=False,
                        last_updated=None,
                        sla_compliance_rate=NO_DATA,
                        rank=None,
                        ranked_participants=0,
                    )
                )
                continue
            ranks = competition_ranks(parts)
            within, divisor = parts.get(authority.id, (0, 0))
            standings.append(
                CampaignStanding(
                    **base,
                    metrics_available=True,
                    last_updated=to_sast(c.refreshed_at),
                    sla_compliance_rate=percent(within, divisor),
                    rank=ranks.get(authority.id),
                    ranked_participants=len(ranks),
                    targets=AuthorityDashboardService._targets(connection, c.id, authority.geographic_unit_id),
                )
            )
        return tuple(standings)

    @staticmethod
    def _targets(connection: Connection, campaign_id: UUID, jurisdiction: str | None) -> tuple[AuthorityTarget, ...]:
        """Targets on the Authority's jurisdiction and the Geographic_Units below it."""
        if jurisdiction is None:
            return ()
        units = connection.execute(_UNITS_BELOW, {"unit_id": jurisdiction, "campaign_id": campaign_id}).all()
        results = unit_targets(connection, campaign_id, [u.id for u in units])
        return tuple(
            AuthorityTarget(
                geographic_unit_id=u.id,
                geographic_unit_name=u.name,
                level=GeographicLevel(u.level),
                **result.model_dump(),
            )
            for u in units
            for result in results.get(u.id, ())
        )

    @staticmethod
    def _breaches(connection: Connection, params: dict[str, Any], now: datetime) -> tuple[AuthoritySlaBreach, ...]:
        return tuple(
            AuthoritySlaBreach(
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
                    Decimal(0),
                    Decimal(str((now - r.repair_due_at).total_seconds() / 3600)).quantize(
                        _ONE_PLACE, rounding=ROUND_HALF_UP
                    ),
                ),
            )
            for r in connection.execute(_BREACHES, params)
        )

    @staticmethod
    def _overdue(connection: Connection, params: dict[str, Any]) -> tuple[OverdueInspection, ...]:
        return tuple(
            OverdueInspection(
                inspection_id=r.inspection_id,
                incident_id=r.incident_id,
                reference_number=r.reference_number,
                work_order_id=r.work_order_id,
                contractor_id=r.contractor_id,
                contractor_name=r.contractor_name,
                severity=None if r.severity is None else Severity(r.severity),
                work_order_closed_at=to_sast(r.work_order_closed_at),
                due_at=to_sast(r.due_at),
                overdue_marked_at=to_sast(r.overdue_marked_at),
            )
            for r in connection.execute(_OVERDUE, params)
        )


__all__ = [
    "DEFAULT_LIST_LIMIT",
    "MAX_FINANCIAL_YEAR",
    "MAX_LIST_LIMIT",
    "MIN_FINANCIAL_YEAR",
    "PERMISSION",
    "AuthorityDashboardService",
    "AuthorityDashboardView",
    "AuthorityNotFound",
    "AuthorityOption",
    "AuthoritySlaBreach",
    "AuthorityTarget",
    "CampaignStanding",
    "ContractorPerformance",
    "FinancialYearView",
    "OverdueInspection",
    "competition_ranks",
    "count_or_no_data",
    "current_financial_year",
    "financial_year_view",
]
