"""Warranty_Periods, warranty rework linkage, the warranty failure rate and drone repair audits
(Requirements 11.2, 11.3, 11.7, 11.8, 23.4).

**Starting a Warranty_Period.** :func:`start_warranty` writes one ``warranty`` row per repair
(an Incident on a Work_Order) in the caller's transaction: on the Work_Order closure date for a
repair not selected for inspection (11.2) and on the date of the pass decision otherwise (11.3).
``period_months`` is the Warranty_Period that applies when it starts and never changes: the
Work_Order's configuration snapshot at closure (the Work_Order was open until then, 18.5), the
Authority configuration in force at the pass decision otherwise. The row copies the Incident
location so new Incidents can be matched to it.

**Rework linkage (11.7, Property 42).** :meth:`WarrantyService.link_new_incident` checks a new
Incident once (``incident.warranty_checked_at``). A repair qualifies when its Incident is
``closed``, its warranty started at or before the new Incident's creation and has not expired
on the SAST date of that creation, and the new Incident lies within the merge distance of the
repair's Authority in force at that creation (geodesic metres). The most recent qualifying
repair applies (latest start; then the later ``started_at``, then the higher id). The new
Incident gets an open ``rework_assignment`` (cause ``warranty claim``) naming the warranty,
the original Work_Order and the original Contractor or in-house team, at a repair cost of R0,
and an Audit_Log ``change`` entry. Its status is unchanged: it is verified and routed as any
other Incident. The Work_Order_Service then refuses to put it on a Work_Order for another
assignee, and refuses a non-zero repair cost when that Work_Order closes. Follow-up Incidents
of cold-mix repairs (10.6) are the planned second stage of the current repair and are only
marked checked; so are Incidents the sweep reaches after they were scheduled, repaired,
closed or rejected (only a ``received``, ``verified`` or ``assigned`` Incident can still be
given to the original Contractor).

The Dedup_Service (and later the Fusion_Engine) call :meth:`WarrantyService.on_incident_created`
after a new Incident commits; :meth:`WarrantyService.link_unchecked_incidents` (Beat) catches
any Incident whose call was lost.

**Warranty failure rate (11.8).** For repairs whose Warranty_Period started in a date range:
the number with at least one Incident linked under 11.7 (rejected Incidents, such as "not a
pothole", do not count), divided by the number of repairs, as a percentage to one decimal.
:meth:`WarrantyService.failure_rates` groups it per Authority, Contractor or Geographic_Unit
(every ancestor of the Incident's Settlement_Area in the closure table, so a Province, District
or the nation includes its parts; unlocated repairs have no Geographic_Unit).

**Drone repair audits (23.4).** :meth:`WarrantyService.select_repair_audits` (Beat, daily)
asks the pluggable :class:`RepairAuditSelector` once per closed repair at 6 and at 12 months
after the start of its Warranty_Period. A selection is stored with an Audit_Log entry and handed
to the :class:`RepairAuditRequester` after commit; the Flight_Request service (task 23.4)
implements it and creates the "repair audit" Flight_Request. Undelivered selections are retried
by :meth:`WarrantyService.deliver_repair_audits`. The default selector selects nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.clock import to_sast
from roadfix_common.config import RANGE_FIELDS, config_in_force
from roadfix_common.domain import DomainModel, IncidentStatus, ReworkCause, WarrantyStartCause
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_qa.rules import REPAIR_AUDIT_MILESTONES, failure_rate_pct, warranty_expires_on

logger = logging.getLogger(__name__)

QA_ACTOR = "qa_service"
"""Audit_Log actor of the QA_Service's automatic actions (a Platform component name)."""
INCIDENT_RECORD_TYPE = "incident"
WARRANTY_RECORD_TYPE = "warranty"
REPORT_PERMISSION = Permission.AUTHORITY_DASHBOARD_READ
MAX_MERGE_DISTANCE_M = float(RANGE_FIELDS["merge_distance_m"].maximum)
DEFAULT_BATCH_SIZE = 200


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_CLOSED = _literal(IncidentStatus.CLOSED.value)
_REJECTED = _literal(IncidentStatus.REJECTED.value)
_CLAIM = _literal(ReworkCause.WARRANTY_CLAIM.value)
_LINKABLE_STATUSES = frozenset(
    s.value for s in (IncidentStatus.RECEIVED, IncidentStatus.VERIFIED, IncidentStatus.ASSIGNED)
)
"""A new Incident not yet scheduled, repaired, closed or rejected can still go to the original Contractor."""


# --- Models -------------------------------------------------------------------------------------


class WarrantyStart(DomainModel):
    warranty_id: UUID
    work_order_id: UUID
    incident_id: UUID
    start_cause: WarrantyStartCause
    starts_on: date
    expires_on: date
    period_months: int


class ReworkLink(DomainModel):
    """A new Incident linked to a repair under warranty (11.7)."""

    rework_id: UUID
    incident_id: UUID
    warranty_id: UUID
    original_incident_id: UUID
    original_work_order_id: UUID
    contractor_id: UUID
    authority_id: str
    repair_cost: Decimal
    distance_m: float
    merge_distance_m: Decimal


class FailureRateGrouping(StrEnum):
    AUTHORITY = "authority"
    CONTRACTOR = "contractor"
    GEOGRAPHIC_UNIT = "geographic_unit"


class FailureRateRow(DomainModel):
    """The warranty failure rate of one Authority, Contractor or Geographic_Unit (11.8)."""

    key: str
    name: str | None = None
    repairs: int
    """Repairs whose Warranty_Period started in the range."""
    failed_repairs: int
    """Of those, repairs with at least one Incident linked under 11.7."""
    failure_rate_pct: Decimal | None


class FailureRateReport(DomainModel):
    group_by: FailureRateGrouping
    start: date
    end: date
    authority_id: str | None
    contractor_id: UUID | None
    rows: tuple[FailureRateRow, ...]


@dataclass(frozen=True, slots=True)
class RepairAuditCandidate:
    """A closed repair reaching 6 or 12 months of its Warranty_Period (23.4)."""

    warranty_id: UUID
    incident_id: UUID
    work_order_id: UUID
    authority_id: str
    contractor_id: UUID
    road_segment_id: str | None
    """The Road_Segment matched to the Incident (6.2), for the Flight_Request."""
    milestone_months: int
    warranty_starts_on: date
    milestone_on: date


@runtime_checkable
class RepairAuditSelector(Protocol):
    """Decides whether a repair gets a drone repair audit; asked once per repair and milestone."""

    def select(self, candidate: RepairAuditCandidate) -> bool: ...


@runtime_checkable
class RepairAuditRequester(Protocol):
    """Receives selected repair audits (the Flight_Request service, task 23.4).

    Raise to leave the request pending for the retry sweep; ignore a repeated
    (``warranty_id``, ``milestone_months``): delivery is at least once.
    """

    def request_repair_audit(self, candidate: RepairAuditCandidate) -> None: ...


class NoRepairAudits:
    """Default :class:`RepairAuditSelector`: selects nothing until task 23 sets the policy."""

    def select(self, candidate: RepairAuditCandidate) -> bool:
        return False


class AllRepairAudits:
    """:class:`RepairAuditSelector` that selects every candidate."""

    def select(self, candidate: RepairAuditCandidate) -> bool:
        return True


class InMemoryRepairAuditRequester:
    """Default :class:`RepairAuditRequester`; keeps the requests in :attr:`requests`."""

    def __init__(self) -> None:
        self.requests: list[RepairAuditCandidate] = []

    def request_repair_audit(self, candidate: RepairAuditCandidate) -> None:
        self.requests.append(candidate)


@dataclass(frozen=True, slots=True)
class RepairAuditSweepResult:
    decided: int = 0
    selected: int = 0
    delivered: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class LinkSweepResult:
    checked: int = 0
    linked: int = 0


# --- SQL ----------------------------------------------------------------------------------------

_INSERT_WARRANTY = text(
    """
    INSERT INTO warranty (work_order_id, incident_id, authority_id, contractor_id, start_cause, inspection_id,
                          started_at, starts_on, period_months, expires_on, config_version, location)
    SELECT :work_order_id, i.id, :authority_id, :contractor_id, :start_cause, :inspection_id,
           :started_at, :starts_on, :period_months, :expires_on, :config_version, i.location
    FROM incident i WHERE i.id = :incident_id
    RETURNING id
    """
)
_LOCK_NEW_INCIDENT = text(
    "SELECT id, status, created_at, warranty_checked_at, follow_up_of_incident_id"
    " FROM incident WHERE id = :id FOR UPDATE"
)
_MARK_CHECKED = text("UPDATE incident SET warranty_checked_at = :now WHERE id = :id")
_WARRANTY_CANDIDATES = text(
    f"""
    SELECT w.id, w.work_order_id, w.incident_id, w.authority_id, w.contractor_id,
           ST_Distance(w.location::geography, n.location::geography) AS distance_m
    FROM incident n
    JOIN warranty w ON ST_DWithin(w.location::geography, n.location::geography, :radius)
    JOIN incident o ON o.id = w.incident_id
    WHERE n.id = :id AND w.incident_id <> n.id AND o.status = {_CLOSED}
      AND w.started_at <= n.created_at AND w.expires_on > :created_on
    ORDER BY w.starts_on DESC, w.started_at DESC, w.id DESC
    """
)
_OPEN_REWORK = text("SELECT id FROM rework_assignment WHERE incident_id = :id AND completed_work_order_id IS NULL")
_INSERT_REWORK = text(
    """
    INSERT INTO rework_assignment (incident_id, authority_id, contractor_id, cause, inspection_id, warranty_id,
                                   original_work_order_id, created_at, created_by)
    VALUES (:incident_id, :authority_id, :contractor_id, :cause, :inspection_id, :warranty_id,
            :original_work_order_id, :now, :actor)
    RETURNING id, repair_cost
    """
)
_UNCHECKED = text(
    "SELECT id FROM incident WHERE warranty_checked_at IS NULL ORDER BY created_at, id LIMIT :limit"
)


def start_warranty(
    connection: Connection,
    *,
    work_order_id: UUID,
    incident_id: UUID,
    authority_id: str,
    contractor_id: UUID,
    cause: WarrantyStartCause,
    started_at: datetime,
    period_months: int,
    config_version: int,
    inspection_id: UUID | None = None,
) -> WarrantyStart:
    """Start the Warranty_Period of one repair in the caller's transaction (11.2, 11.3)."""
    starts_on = to_sast(started_at).date()
    expires_on = warranty_expires_on(starts_on, period_months)
    warranty_id = connection.execute(
        _INSERT_WARRANTY,
        {
            "work_order_id": work_order_id,
            "incident_id": incident_id,
            "authority_id": authority_id,
            "contractor_id": contractor_id,
            "start_cause": cause.value,
            "inspection_id": inspection_id,
            "started_at": started_at,
            "starts_on": starts_on,
            "period_months": period_months,
            "expires_on": expires_on,
            "config_version": config_version,
        },
    ).scalar_one()
    return WarrantyStart(
        warranty_id=warranty_id,
        work_order_id=work_order_id,
        incident_id=incident_id,
        start_cause=cause,
        starts_on=starts_on,
        expires_on=expires_on,
        period_months=period_months,
    )


def insert_rework(
    connection: Connection,
    *,
    incident_id: UUID,
    authority_id: str,
    contractor_id: UUID,
    cause: ReworkCause,
    original_work_order_id: UUID,
    now: datetime,
    actor: str,
    inspection_id: UUID | None = None,
    warranty_id: UUID | None = None,
) -> tuple[UUID, Decimal]:
    """An open rework of the Incident by the original Contractor at R0 (11.4, 11.7)."""
    row = connection.execute(
        _INSERT_REWORK,
        {
            "incident_id": incident_id,
            "authority_id": authority_id,
            "contractor_id": contractor_id,
            "cause": cause.value,
            "inspection_id": inspection_id,
            "warranty_id": warranty_id,
            "original_work_order_id": original_work_order_id,
            "now": now,
            "actor": actor,
        },
    ).one()
    return row.id, row.repair_cost


_REPAIRS = f"""
    WITH repairs AS (
        SELECT w.id, w.authority_id, w.contractor_id,
               COALESCE(i.settlement_area_id, i.municipality_id, i.province_id) AS unit_id,
               EXISTS (SELECT 1 FROM rework_assignment r JOIN incident n ON n.id = r.incident_id
                       WHERE r.warranty_id = w.id AND r.cause = {_CLAIM} AND n.status <> {_REJECTED}) AS failed
        FROM warranty w JOIN incident i ON i.id = w.incident_id
        WHERE w.starts_on BETWEEN :start AND :end
          AND (CAST(:authority_id AS text) IS NULL OR w.authority_id = :authority_id)
          AND (CAST(:contractor_id AS uuid) IS NULL OR w.contractor_id = :contractor_id)
          AND (:all_authorities OR w.authority_id = ANY(CAST(:authorities AS text[])))
    )
"""
_COUNTS = "count(DISTINCT r.id) AS repairs, count(DISTINCT r.id) FILTER (WHERE r.failed) AS failed"
_FAILURE_RATES: dict[FailureRateGrouping, Any] = {
    FailureRateGrouping.AUTHORITY: text(
        _REPAIRS + f"SELECT r.authority_id AS key, a.name, {_COUNTS} FROM repairs r"
        " JOIN authority a ON a.id = r.authority_id GROUP BY r.authority_id, a.name ORDER BY key"
    ),
    FailureRateGrouping.CONTRACTOR: text(
        _REPAIRS + f"SELECT CAST(r.contractor_id AS text) AS key, c.name, {_COUNTS} FROM repairs r"
        " JOIN contractor c ON c.id = r.contractor_id GROUP BY r.contractor_id, c.name ORDER BY key"
    ),
    FailureRateGrouping.GEOGRAPHIC_UNIT: text(
        _REPAIRS + f"SELECT g.id AS key, g.name, {_COUNTS} FROM repairs r"
        " JOIN geographic_closure gc ON gc.descendant_id = r.unit_id"
        " JOIN geographic_unit g ON g.id = gc.ancestor_id GROUP BY g.id, g.name ORDER BY key"
    ),
}
_AUDIT_COLUMNS = (
    "w.id AS warranty_id, w.incident_id, w.work_order_id, w.authority_id, w.contractor_id, i.road_segment_id,"
    " w.starts_on, CAST(w.starts_on + make_interval(months => {months}) AS date) AS milestone_on"
)
_AUDITS_DUE = text(
    f"""
    SELECT {_AUDIT_COLUMNS.format(months="CAST(:months AS integer)")}
    FROM warranty w JOIN incident i ON i.id = w.incident_id
    WHERE i.status = {_CLOSED} AND w.starts_on + make_interval(months => CAST(:months AS integer)) <= :today
      AND NOT EXISTS (SELECT 1 FROM repair_audit_selection s
                      WHERE s.warranty_id = w.id AND s.milestone_months = :months)
    ORDER BY w.starts_on, w.id LIMIT :limit
    FOR UPDATE OF w SKIP LOCKED
    """
)
_INSERT_AUDIT_DECISION = text(
    "INSERT INTO repair_audit_selection (warranty_id, milestone_months, decided_at, selected)"
    " VALUES (:warranty_id, :months, :now, :selected) ON CONFLICT DO NOTHING RETURNING warranty_id"
)
_UNDELIVERED_AUDITS = text(
    f"""
    SELECT s.milestone_months AS months, {_AUDIT_COLUMNS.format(months="s.milestone_months")}
    FROM repair_audit_selection s JOIN warranty w ON w.id = s.warranty_id JOIN incident i ON i.id = w.incident_id
    WHERE s.selected AND s.requested_at IS NULL
    ORDER BY s.decided_at, s.warranty_id, s.milestone_months LIMIT :limit
    FOR UPDATE OF s SKIP LOCKED
    """
)
_AUDIT_DELIVERED = text(
    "UPDATE repair_audit_selection SET requested_at = :now, last_error = NULL"
    " WHERE warranty_id = :warranty_id AND milestone_months = :months"
)
_AUDIT_FAILED = text(
    "UPDATE repair_audit_selection SET last_error = :error WHERE warranty_id = :warranty_id AND milestone_months = :months"
)


def _candidate(row: Any, months: int) -> RepairAuditCandidate:
    return RepairAuditCandidate(
        warranty_id=row.warranty_id,
        incident_id=row.incident_id,
        work_order_id=row.work_order_id,
        authority_id=row.authority_id,
        contractor_id=row.contractor_id,
        road_segment_id=row.road_segment_id,
        milestone_months=months,
        warranty_starts_on=row.starts_on,
        milestone_on=row.milestone_on,
    )


# --- Service ------------------------------------------------------------------------------------


class WarrantyService:
    """Warranty rework linkage, the warranty failure rate and repair audit selection."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        audit_selector: RepairAuditSelector | None = None,
        audit_requester: RepairAuditRequester | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        self._factory = factory
        self._access = access
        self.audit_selector: RepairAuditSelector = audit_selector if audit_selector is not None else NoRepairAudits()
        self.audit_requester: RepairAuditRequester = (
            audit_requester if audit_requester is not None else InMemoryRepairAuditRequester()
        )
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    # -- rework linkage (11.7) -------------------------------------------------------------------

    def on_incident_created(self, incident_id: UUID) -> None:
        """``on_incident_created`` hook: link the new Incident now; the sweep retries a failure."""
        try:
            self.link_new_incident(incident_id)
        except Exception:
            logger.warning("warranty rework check of Incident %s failed; the sweep will retry", incident_id, exc_info=True)

    def link_new_incident(self, incident_id: UUID) -> ReworkLink | None:
        """Check a new Incident once and link it to the most recent repair under warranty, if any."""
        with self._factory() as session, session.begin():
            connection = session.connection()
            now = self.audit.clock.now()
            row = connection.execute(_LOCK_NEW_INCIDENT, {"id": incident_id}).one_or_none()
            if row is None or row.warranty_checked_at is not None:
                return None
            connection.execute(_MARK_CHECKED, {"id": incident_id, "now": now})
            if row.follow_up_of_incident_id is not None or row.status not in _LINKABLE_STATUSES:
                return None
            if connection.execute(_OPEN_REWORK, {"id": incident_id}).first() is not None:
                return None
            link = self._qualifying(connection, incident_id, row.created_at)
            if link is None:
                return None
            warranty, distance, merge_distance = link
            rework_id, cost = insert_rework(
                connection,
                incident_id=incident_id,
                authority_id=warranty.authority_id,
                contractor_id=warranty.contractor_id,
                cause=ReworkCause.WARRANTY_CLAIM,
                original_work_order_id=warranty.work_order_id,
                now=now,
                actor=QA_ACTOR,
                warranty_id=warranty.id,
            )
            result = ReworkLink(
                rework_id=rework_id,
                incident_id=incident_id,
                warranty_id=warranty.id,
                original_incident_id=warranty.incident_id,
                original_work_order_id=warranty.work_order_id,
                contractor_id=warranty.contractor_id,
                authority_id=warranty.authority_id,
                repair_cost=cost,
                distance_m=distance,
                merge_distance_m=merge_distance,
            )
            self.audit.append(
                session,
                AuditRecord(
                    actor=QA_ACTOR,
                    action_type=AuditActionType.CHANGE,
                    record_type=INCIDENT_RECORD_TYPE,
                    record_id=str(incident_id),
                    previous_value={"rework_assignment": None},
                    new_value={"rework_assignment": result.model_dump(mode="json"), "cause": ReworkCause.WARRANTY_CLAIM},
                ),
            )
        return result

    @staticmethod
    def _qualifying(connection: Connection, incident_id: UUID, created_at: datetime) -> tuple[Any, float, Decimal] | None:
        """The most recent repair under warranty within its Authority's merge distance."""
        rows = connection.execute(
            _WARRANTY_CANDIDATES,
            {"id": incident_id, "radius": MAX_MERGE_DISTANCE_M, "created_on": to_sast(created_at).date()},
        ).all()
        distances: dict[str, Decimal] = {}
        for row in rows:
            if row.authority_id not in distances:
                distances[row.authority_id] = config_in_force(connection, row.authority_id, created_at).merge_distance_m
            merge_distance = distances[row.authority_id]
            if row.distance_m <= float(merge_distance):
                return row, round(float(row.distance_m), 2), merge_distance
        return None

    def link_unchecked_incidents(self, limit: int | None = None) -> LinkSweepResult:
        """Sweep: check every Incident not yet checked for warranty rework linkage."""
        with self._factory() as session:
            ids = session.execute(_UNCHECKED, {"limit": limit or self._batch_size}).scalars().all()
        linked = 0
        for incident_id in ids:
            try:
                if self.link_new_incident(incident_id) is not None:
                    linked += 1
            except Exception:
                logger.warning("warranty rework check of Incident %s failed", incident_id, exc_info=True)
        return LinkSweepResult(checked=len(ids), linked=linked)

    # -- warranty failure rate (11.8) ------------------------------------------------------------

    def failure_rates(
        self,
        principal: Principal,
        *,
        start: date,
        end: date,
        group_by: FailureRateGrouping = FailureRateGrouping.AUTHORITY,
        authority_id: str | None = None,
        contractor_id: UUID | None = None,
    ) -> FailureRateReport:
        """The warranty failure rate of repairs whose Warranty_Period started from ``start`` to ``end``.

        Without ``authority_id`` the report covers every Authority the caller may see
        (``authority_dashboard:read``). Raises ``AccessDenied`` or ``ValueError`` (``end`` before ``start``).
        """
        if end < start:
            raise ValueError("The end of the date range is before its start")
        resource = ResourceRef("warranty_failure_rate", authority_id or "all", ResourceScope(authority_id=authority_id))
        self._access.require(principal, REPORT_PERMISSION, resource)
        visible = principal.authority_filter(REPORT_PERMISSION)
        if authority_id is not None or not visible:
            self._access.authorize(principal, REPORT_PERMISSION, resource)
        params = {
            "start": start,
            "end": end,
            "authority_id": authority_id,
            "contractor_id": contractor_id,
            "all_authorities": visible is None,
            "authorities": sorted(visible or ()),
        }
        with self._factory() as session:
            rows = session.execute(_FAILURE_RATES[group_by], params).all()
        return FailureRateReport(
            group_by=group_by,
            start=start,
            end=end,
            authority_id=authority_id,
            contractor_id=contractor_id,
            rows=tuple(
                FailureRateRow(
                    key=r.key,
                    name=r.name,
                    repairs=r.repairs,
                    failed_repairs=r.failed,
                    failure_rate_pct=failure_rate_pct(r.failed, r.repairs),
                )
                for r in rows
            ),
        )

    # -- drone repair audits (23.4) --------------------------------------------------------------

    def select_repair_audits(self, milestones: Sequence[int] = REPAIR_AUDIT_MILESTONES) -> RepairAuditSweepResult:
        """Decide once per closed repair at each milestone reached; deliver the selections."""
        decided = selected = 0
        for months in milestones:
            while True:
                with self._factory() as session, session.begin():
                    connection = session.connection()
                    now = self.audit.clock.now()
                    rows = connection.execute(
                        _AUDITS_DUE, {"months": months, "today": now.date(), "limit": self._batch_size}
                    ).all()
                    for row in rows:
                        candidate = _candidate(row, months)
                        choice = bool(self.audit_selector.select(candidate))
                        stored = connection.execute(
                            _INSERT_AUDIT_DECISION,
                            {"warranty_id": candidate.warranty_id, "months": months, "now": now, "selected": choice},
                        ).first()
                        if stored is None:
                            continue
                        decided += 1
                        if choice:
                            selected += 1
                            self.audit.append(
                                session,
                                AuditRecord(
                                    actor=QA_ACTOR,
                                    action_type=AuditActionType.CREATE,
                                    record_type=WARRANTY_RECORD_TYPE,
                                    record_id=str(candidate.warranty_id),
                                    new_value={
                                        "repair_audit": "selected",
                                        "milestone_months": months,
                                        "incident_id": candidate.incident_id,
                                        "road_segment_id": candidate.road_segment_id,
                                    },
                                ),
                            )
                if len(rows) < self._batch_size:
                    break
        delivery = self.deliver_repair_audits()
        return RepairAuditSweepResult(
            decided=decided, selected=selected, delivered=delivery.delivered, failed=delivery.failed
        )

    def deliver_repair_audits(self) -> RepairAuditSweepResult:
        """Hand every selected, undelivered repair audit to the requester; failures stay pending."""
        delivered = failed = 0
        with self._factory() as session, session.begin():
            connection = session.connection()
            for row in connection.execute(_UNDELIVERED_AUDITS, {"limit": self._batch_size}).all():
                key = {"warranty_id": row.warranty_id, "months": row.months}
                try:
                    self.audit_requester.request_repair_audit(_candidate(row, row.months))
                except Exception as exc:
                    logger.warning("repair audit %s not delivered", key, exc_info=True)
                    connection.execute(_AUDIT_FAILED, {**key, "error": f"{type(exc).__name__}: {exc}"[:500]})
                    failed += 1
                    continue
                connection.execute(_AUDIT_DELIVERED, {**key, "now": self.audit.clock.now()})
                delivered += 1
        return RepairAuditSweepResult(delivered=delivered, failed=failed)



__all__ = [
    "DEFAULT_BATCH_SIZE",
    "QA_ACTOR",
    "WARRANTY_RECORD_TYPE",
    "AllRepairAudits",
    "FailureRateGrouping",
    "FailureRateReport",
    "FailureRateRow",
    "InMemoryRepairAuditRequester",
    "LinkSweepResult",
    "NoRepairAudits",
    "RepairAuditCandidate",
    "RepairAuditRequester",
    "RepairAuditSelector",
    "RepairAuditSweepResult",
    "ReworkLink",
    "WarrantyService",
    "WarrantyStart",
    "insert_rework",
    "start_warranty",
]
