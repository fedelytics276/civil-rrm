"""Routing of verified Incidents, War_Room assignment and the auto-assignment rate
(Requirements 6.2, 6.3, 6.4, 6.5, 6.11, 18.7).

:class:`RoutingService` holds the logic; :mod:`roadfix_routing.tasks` (Celery) and
:mod:`roadfix_routing.api` (FastAPI) only call it.

**Routing (6.2-6.4, 18.7).** A ``verified`` Incident with ``routed_at`` NULL is waiting for
routing. :meth:`~RoutingService.route_incident` routes one (on the ``verified`` status-change
event) and :meth:`~RoutingService.route_pending` sweeps all of them, because events are
published after commit and may be lost. For each Incident the Routing_Engine reads the
Road_Segments within 30 m (:func:`~roadfix_routing.engine.find_candidates`) and decides
(:func:`~roadfix_routing.engine.decide_route`):

* unique nearest owner: if that Authority is routing-blocked (no acknowledgement SLA or Low
  repair SLA, 18.7) the Incident stays ``verified`` and goes to the War_Room triage queue as
  ``routing blocked`` with the missing values; otherwise it becomes ``assigned`` to the owner,
  with the matched Road_Segment, ``assigned_at``, the Authority configuration snapshot (18.5)
  and an ``incident_assignment`` row of method ``routing engine``;
* ``ambiguous ownership`` / ``no road match``: the Incident stays ``verified`` and unassigned
  and goes to the War_Room triage queue with that reason and the candidate segments.

Every evaluation sets ``routed_at`` and writes one Audit_Log entry in the same transaction,
actor :data:`ROUTING_ACTOR`. An assignment publishes an
:class:`~roadfix_common.events.IncidentStatusChanged` (cause ``routed``) after commit.

**Unblocking.** The sweep also re-routes Incidents queued as ``routing blocked`` whose
Authority has since saved both mandatory SLA values, so they need no War_Room action.

**War_Room assignment (6.5).** :meth:`~RoutingService.assign_from_triage` assigns an Incident
in the routing part of the triage queue to the chosen Authority, resolves its routing triage
items, and audits and publishes the change (cause ``war room assignment``). An Authority that
is itself routing-blocked is refused: the SLA clocks of the assignment need both values.

**Auto-assignment rate (6.11).** :meth:`~RoutingService.auto_assignment_rate` reports, for
Incidents verified in a SAST date range, the share whose only assignment is a Routing_Engine
assignment (no later War_Room or ownership-dispute assignment). Nationally the divisor is
every Incident verified in the range; per Authority it is those Incidents currently assigned
to that Authority.

**For the Escalation_Service and ownership disputes (tasks 7.2, 7.3).** ``incident.assigned_at``
starts the acknowledgement SLA of the current assignment; ``verified_at`` stays the repair
SLA start. ``incident.road_segment_id`` is the Road_Segment matched by the Routing_Engine
(criterion 6.8 updates its owner). A reassignment appends an ``incident_assignment`` row of
method ``ownership dispute`` with ``previous_authority_id``, which removes the Incident from
the auto-assignment numerator.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from pydantic import Field
from sqlalchemy import Connection, Row, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditEntry, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.clock import SAST
from roadfix_common.config import (
    AuthorityNotFound,
    RoutingStatus,
    routing_blocked_authorities,
    routing_status,
    snapshot_incident,
)
from roadfix_common.domain import (
    ROUTING_TRIAGE_REASONS,
    AssignmentMethod,
    DomainModel,
    IncidentStatus,
    Severity,
    TriageReason,
)
from roadfix_common.events import (
    IncidentStatusChanged,
    InMemoryStatusChangeBus,
    StatusChangeCause,
    StatusChangePublisher,
)
from roadfix_routing.engine import ROUTING_RADIUS_M, RouteDecision, RouteKind, SegmentCandidate, decide_route, find_candidates

logger = logging.getLogger(__name__)

ROUTING_ACTOR = "routing_engine"
"""Audit_Log actor of automatic routing (a Platform component name, Requirement 16.1)."""
INCIDENT_RECORD_TYPE = "incident"
TRIAGE_QUEUE_RECORD_TYPE = "triage_queue"
AUTO_ASSIGNMENT_RATE_RECORD_TYPE = "auto_assignment_rate"
DEFAULT_BATCH_SIZE = 200

_ROUTING_REASONS = sorted(r.value for r in ROUTING_TRIAGE_REASONS)
_KIND_REASON = {
    RouteKind.AMBIGUOUS_OWNERSHIP: TriageReason.AMBIGUOUS_OWNERSHIP,
    RouteKind.NO_ROAD_MATCH: TriageReason.NO_ROAD_MATCH,
}


# --- Results and errors -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RoutingOutcome:
    """What the Routing_Engine did with one Incident."""

    incident_id: UUID
    decision: RouteDecision
    authority_id: str | None
    """The Authority the Incident was assigned to, or ``None`` if it was queued."""
    triage_reason: TriageReason | None
    """The War_Room triage queue reason, or ``None`` if it was assigned."""


@dataclass(frozen=True, slots=True)
class RoutingSweepResult:
    evaluated: int = 0
    assigned: int = 0
    queued: int = 0

    def __add__(self, other: RoutingSweepResult) -> RoutingSweepResult:
        return RoutingSweepResult(
            self.evaluated + other.evaluated, self.assigned + other.assigned, self.queued + other.queued
        )


class WarRoomAssignmentRequest(DomainModel):
    """The Authority a War_Room_Operator assigns an Incident to (Requirement 6.5)."""

    authority_id: str = Field(min_length=1, max_length=100)


class AuthorityAssignment(DomainModel):
    incident_id: UUID
    authority_id: str
    status: IncidentStatus
    method: AssignmentMethod
    assigned_at: datetime
    road_segment_id: str | None
    resolved_reasons: tuple[TriageReason, ...]


class RoutingTriageItem(DomainModel):
    incident_id: UUID
    reason: TriageReason
    status: IncidentStatus
    severity: Severity | None
    longitude: float
    latitude: float
    verified_at: datetime | None
    queued_at: datetime
    detail: dict[str, Any]


class RoutingTriageQueue(DomainModel):
    """The routing part of the War_Room triage queue, oldest first, with counts per reason."""

    counts: dict[TriageReason, int]
    items: tuple[RoutingTriageItem, ...]


class AutoAssignmentRate(DomainModel):
    authority_id: str | None
    """``None`` for the national figure."""
    verified_count: int
    auto_assigned_count: int
    rate_pct: float | None
    """Percentage to one decimal place; ``None`` when no Incident was verified in the range."""


class AutoAssignmentRateReport(DomainModel):
    date_from: date
    date_to: date
    national: AutoAssignmentRate
    authorities: tuple[AutoAssignmentRate, ...]


class RoutingError(Exception):
    """Base of the War_Room assignment and report refusals."""


class IncidentNotFound(RoutingError, LookupError):
    def __init__(self, incident_id: UUID) -> None:
        super().__init__(f"Incident {incident_id} does not exist")


class IncidentNotInRoutingQueue(RoutingError):
    """The Incident is not a verified, unassigned Incident in the routing part of the triage queue."""

    def __init__(self, incident_id: UUID) -> None:
        super().__init__(
            f"Incident {incident_id} is not in the War_Room triage queue for ambiguous ownership,"
            " no road match or routing blocked"
        )


class RoutingInputInvalid(RoutingError, ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


def rate_pct(numerator: int, denominator: int) -> float | None:
    """``numerator / denominator`` as a percentage to one decimal place (half up), or ``None``."""
    if denominator == 0:
        return None
    value = (Decimal(numerator) * 100 / Decimal(denominator)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return float(value)


# --- SQL ----------------------------------------------------------------------------------------

_INCIDENT_COLUMNS = "i.id, i.status, i.severity, i.authority_id, i.routed_at"
_LOCK_INCIDENT = text(f"SELECT {_INCIDENT_COLUMNS} FROM incident i WHERE i.id = :id FOR UPDATE")
_LOCK_PENDING = text(
    f"""
    SELECT {_INCIDENT_COLUMNS} FROM incident i
    WHERE i.status = '{IncidentStatus.VERIFIED.value}' AND i.routed_at IS NULL
    ORDER BY i.verified_at, i.id
    LIMIT :limit
    FOR UPDATE SKIP LOCKED
    """
)
_LOCK_UNBLOCKED = text(
    f"""
    SELECT {_INCIDENT_COLUMNS} FROM incident i
    JOIN triage_queue_item q
      ON q.incident_id = i.id AND q.reason = '{TriageReason.ROUTING_BLOCKED.value}' AND q.resolved_at IS NULL
    WHERE i.status = '{IncidentStatus.VERIFIED.value}' AND i.authority_id IS NULL
      AND NOT (coalesce(q.detail ->> 'authority_id', '') = ANY(CAST(:blocked AS text[])))
      AND NOT (i.id = ANY(CAST(:seen AS uuid[])))
    ORDER BY q.queued_at, i.id
    LIMIT :limit
    FOR UPDATE OF i SKIP LOCKED
    """
)
_ASSIGN = text(
    """
    UPDATE incident SET
        status = :status,
        authority_id = :authority_id,
        road_segment_id = :road_segment_id,
        assigned_at = :now,
        routed_at = coalesce(routed_at, :now),
        updated_at = :now
    WHERE id = :id
    """
)
_MARK_ROUTED = text("UPDATE incident SET routed_at = :now, updated_at = :now WHERE id = :id")
_INSERT_ASSIGNMENT = text(
    """
    INSERT INTO incident_assignment
        (incident_id, authority_id, previous_authority_id, method, road_segment_id, distance_m, assigned_at, assigned_by)
    VALUES (:incident_id, :authority_id, :previous_authority_id, :method, :road_segment_id, :distance_m, :now, :actor)
    """
)
_ENQUEUE = text(
    """
    INSERT INTO triage_queue_item (incident_id, reason, detail, queued_at)
    VALUES (:id, :reason, CAST(:detail AS jsonb), :now)
    ON CONFLICT (incident_id, reason) WHERE resolved_at IS NULL
    DO UPDATE SET detail = EXCLUDED.detail
    """
)
_RESOLVE_ROUTING_ITEMS = text(
    """
    UPDATE triage_queue_item SET resolved_at = :now, resolved_by = :actor
    WHERE incident_id = :id AND resolved_at IS NULL
      AND reason = ANY(CAST(:reasons AS text[]))
    RETURNING reason
    """
)
_OPEN_ROUTING_ITEMS = text(
    """
    SELECT reason, detail FROM triage_queue_item
    WHERE incident_id = :id AND resolved_at IS NULL AND reason = ANY(CAST(:reasons AS text[]))
    ORDER BY queued_at, id
    """
)
_AUTHORITY_EXISTS = text("SELECT EXISTS (SELECT 1 FROM authority WHERE id = :id)")
_QUEUE_COUNTS = text(
    """
    SELECT reason, count(*) AS n FROM triage_queue_item
    WHERE resolved_at IS NULL AND reason = ANY(CAST(:reasons AS text[]))
    GROUP BY reason
    """
)
_QUEUE = text(
    """
    SELECT q.reason, q.detail, q.queued_at, i.id, i.status, i.severity, i.verified_at,
           ST_X(i.location) AS longitude, ST_Y(i.location) AS latitude
    FROM triage_queue_item q JOIN incident i ON i.id = q.incident_id
    WHERE q.resolved_at IS NULL AND q.reason = ANY(CAST(:reasons AS text[]))
    ORDER BY q.queued_at, q.id
    LIMIT :limit OFFSET :offset
    """
)
_RATE = text(
    f"""
    WITH verified AS (
        SELECT id, authority_id FROM incident
        WHERE verified_at >= :start AND verified_at < :end
    ),
    auto AS (
        SELECT a.incident_id
        FROM incident_assignment a JOIN verified v ON v.id = a.incident_id
        GROUP BY a.incident_id
        HAVING count(*) = 1 AND bool_and(a.method = '{AssignmentMethod.ROUTING_ENGINE.value}')
    )
    SELECT v.authority_id, count(*) AS verified_count, count(auto.incident_id) AS auto_assigned_count
    FROM verified v LEFT JOIN auto ON auto.incident_id = v.id
    GROUP BY v.authority_id
    """
)
_AUTHORITIES = text("SELECT id FROM authority ORDER BY id")


def _jsonb(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True)


def _severity(value: str | None) -> Severity | None:
    return None if value is None else Severity(value)


# --- Service ------------------------------------------------------------------------------------


class RoutingService:
    """Assigns verified Incidents to owning Authorities and keeps the routing triage queue."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        publisher: StatusChangePublisher | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._factory = factory
        self._access = access
        self.publisher: StatusChangePublisher = publisher if publisher is not None else InMemoryStatusChangeBus()
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    # --- Automatic routing ------------------------------------------------------------------

    def handle_status_change(self, event: IncidentStatusChanged) -> RoutingOutcome | None:
        """Status-change subscriber: route an Incident when it becomes ``verified``."""
        if event.new_status is not IncidentStatus.VERIFIED:
            return None
        return self.route_incident(event.incident_id)

    def route_incident(self, incident_id: UUID) -> RoutingOutcome | None:
        """Route one verified Incident (Requirement 6.2).

        Idempotent: returns ``None`` without changes if the Incident does not exist, is not
        ``verified``, already has an Authority or was already routed.
        """
        with self._factory() as session, session.begin():
            connection = session.connection()
            row = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
            if (
                row is None
                or row.status != IncidentStatus.VERIFIED.value
                or row.authority_id is not None
                or row.routed_at is not None
            ):
                return None
            [(outcome, event)] = self._apply(connection, [row])
        self._publish(event)
        return outcome

    def route_pending(self) -> RoutingSweepResult:
        """Route every verified Incident not yet routed, then retry newly unblocked Authorities."""

        def pending(connection: Connection, _seen: list[UUID]) -> Sequence[Row[Any]]:
            return connection.execute(_LOCK_PENDING, {"limit": self._batch_size}).all()

        def unblocked(connection: Connection, seen: list[UUID]) -> Sequence[Row[Any]]:
            blocked = [s.authority_id for s in routing_blocked_authorities(connection)]
            return connection.execute(
                _LOCK_UNBLOCKED, {"blocked": blocked, "seen": seen, "limit": self._batch_size}
            ).all()

        return self._sweep(pending) + self._sweep(unblocked)

    def _sweep(self, select: Callable[[Connection, list[UUID]], Sequence[Row[Any]]]) -> RoutingSweepResult:
        result = RoutingSweepResult()
        seen: list[UUID] = []
        while True:
            with self._factory() as session, session.begin():
                connection = session.connection()
                rows = select(connection, seen)
                if not rows:
                    break
                applied = self._apply(connection, rows)
            seen.extend(r.id for r in rows)
            for _, event in applied:
                self._publish(event)
            assigned = sum(o.authority_id is not None for o, _ in applied)
            result = result + RoutingSweepResult(len(applied), assigned, len(applied) - assigned)
            if len(rows) < self._batch_size:
                break
        return result

    def _apply(
        self, connection: Connection, rows: Sequence[Row[Any]]
    ) -> list[tuple[RoutingOutcome, IncidentStatusChanged | None]]:
        """Decide and store the routing of locked verified ``rows``; audit each."""
        candidates = find_candidates(connection, [r.id for r in rows])
        statuses: dict[str, RoutingStatus] = {}
        now = self.audit.clock.now()
        results = []
        for row in rows:
            decision = decide_route(candidates.get(row.id, ()))
            if decision.kind is RouteKind.ASSIGN:
                assert decision.match is not None
                owner = decision.match.owner_authority_id
                if owner not in statuses:
                    statuses[owner] = routing_status(connection, owner)
                if not statuses[owner].blocked:
                    results.append(self._assign_routed(connection, row, decision.match, decision, now))
                    continue
                detail = {
                    "authority_id": owner,
                    "missing": [{"field": m.field, "label": m.label} for m in statuses[owner].missing],
                    **decision.match.as_detail(),
                }
                results.append((self._queue(connection, row, decision, TriageReason.ROUTING_BLOCKED, detail, now), None))
                continue
            reason = _KIND_REASON[decision.kind]
            detail = {"radius_m": ROUTING_RADIUS_M, "candidates": [c.as_detail() for c in decision.tied]}
            results.append((self._queue(connection, row, decision, reason, detail, now), None))
        return results

    def _assign_routed(
        self,
        connection: Connection,
        row: Row[Any],
        match: SegmentCandidate,
        decision: RouteDecision,
        now: datetime,
    ) -> tuple[RoutingOutcome, IncidentStatusChanged]:
        authority = match.owner_authority_id
        resolved = self._set_assigned(
            connection,
            row.id,
            authority,
            match.road_segment_id,
            match.distance_m,
            AssignmentMethod.ROUTING_ENGINE,
            ROUTING_ACTOR,
            now,
        )
        snapshot = snapshot_incident(connection, row.id, onboarded_at=now)
        entry = self.audit.append(
            connection,
            AuditRecord(
                actor=ROUTING_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(row.id),
                previous_value={"status": row.status, "authority_id": None, "road_segment_id": None},
                new_value={
                    "status": IncidentStatus.ASSIGNED,
                    "authority_id": authority,
                    "road_segment_id": match.road_segment_id,
                    "distance_m": round(match.distance_m, 3),
                    "assigned_at": now,
                    "routing": StatusChangeCause.ROUTED,
                    "method": AssignmentMethod.ROUTING_ENGINE,
                    "config_version": None if snapshot is None else snapshot.version,
                    "resolved_triage_reasons": list(resolved),
                },
            ),
        )
        event = self._event(row, authority, StatusChangeCause.ROUTED, entry)
        return RoutingOutcome(row.id, decision, authority, None), event

    def _queue(
        self,
        connection: Connection,
        row: Row[Any],
        decision: RouteDecision,
        reason: TriageReason,
        detail: dict[str, Any],
        now: datetime,
    ) -> RoutingOutcome:
        """Leave the Incident unassigned and place it in the triage queue with ``reason`` only."""
        connection.execute(_MARK_ROUTED, {"id": row.id, "now": now})
        others = [r for r in _ROUTING_REASONS if r != reason.value]
        connection.execute(
            _RESOLVE_ROUTING_ITEMS, {"id": row.id, "reasons": others, "now": now, "actor": ROUTING_ACTOR}
        ).all()
        connection.execute(_ENQUEUE, {"id": row.id, "reason": reason.value, "detail": _jsonb(detail), "now": now})
        self.audit.append(
            connection,
            AuditRecord(
                actor=ROUTING_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(row.id),
                previous_value={"routed_at": row.routed_at},
                new_value={"routed_at": now, "routing": reason, "triage_detail": detail},
            ),
        )
        return RoutingOutcome(row.id, decision, None, reason)

    @staticmethod
    def _set_assigned(
        connection: Connection,
        incident_id: UUID,
        authority_id: str,
        road_segment_id: str | None,
        distance_m: float | None,
        method: AssignmentMethod,
        actor: str,
        now: datetime,
    ) -> tuple[TriageReason, ...]:
        """Assign the locked Incident, append its history row and resolve its routing triage items."""
        connection.execute(
            _ASSIGN,
            {
                "id": incident_id,
                "status": IncidentStatus.ASSIGNED.value,
                "authority_id": authority_id,
                "road_segment_id": road_segment_id,
                "now": now,
            },
        )
        connection.execute(
            _INSERT_ASSIGNMENT,
            {
                "incident_id": incident_id,
                "authority_id": authority_id,
                "previous_authority_id": None,
                "method": method.value,
                "road_segment_id": road_segment_id,
                "distance_m": None if distance_m is None else round(distance_m, 3),
                "now": now,
                "actor": actor,
            },
        )
        resolved = connection.execute(
            _RESOLVE_ROUTING_ITEMS, {"id": incident_id, "reasons": _ROUTING_REASONS, "now": now, "actor": actor}
        ).scalars()
        return tuple(sorted(TriageReason(r) for r in resolved))

    # --- War_Room ---------------------------------------------------------------------------

    def assign_from_triage(
        self, principal: Principal, incident_id: UUID, request: WarRoomAssignmentRequest
    ) -> AuthorityAssignment:
        """Assign an Incident in the routing triage queue to an Authority (Requirement 6.5).

        Raises ``AccessDenied``, :class:`IncidentNotFound`, :class:`IncidentNotInRoutingQueue`,
        :class:`RoutingInputInvalid` (unknown or routing-blocked Authority) or ``AuditWriteError``.
        """
        permission = Permission.INCIDENT_AUTHORITY_ASSIGN
        self._access.require(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id)))
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            row = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
            if row is None:
                raise IncidentNotFound(incident_id)
            scope = ResourceScope(authority_id=row.authority_id)
            self._access.authorize(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id), scope))
            items = connection.execute(_OPEN_ROUTING_ITEMS, {"id": incident_id, "reasons": _ROUTING_REASONS}).all()
            if row.status != IncidentStatus.VERIFIED.value or row.authority_id is not None or not items:
                raise IncidentNotInRoutingQueue(incident_id)
            authority = request.authority_id
            self._check_assignable(connection, authority)
            match = _queued_segment(items, authority)
            now = self.audit.clock.now()
            resolved = self._set_assigned(
                connection,
                incident_id,
                authority,
                None if match is None else match.road_segment_id,
                None if match is None else match.distance_m,
                AssignmentMethod.WAR_ROOM,
                principal.subject,
                now,
            )
            snapshot = snapshot_incident(connection, incident_id, onboarded_at=now)
            entry = tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CHANGE,
                    record_type=INCIDENT_RECORD_TYPE,
                    record_id=str(incident_id),
                    previous_value={
                        "status": row.status,
                        "authority_id": None,
                        "triage_reasons": [i.reason for i in items],
                    },
                    new_value={
                        "status": IncidentStatus.ASSIGNED,
                        "authority_id": authority,
                        "road_segment_id": None if match is None else match.road_segment_id,
                        "assigned_at": now,
                        "routing": StatusChangeCause.WAR_ROOM_ASSIGNED,
                        "method": AssignmentMethod.WAR_ROOM,
                        "config_version": None if snapshot is None else snapshot.version,
                        "resolved_triage_reasons": list(resolved),
                    },
                )
            )
            event = self._event(row, authority, StatusChangeCause.WAR_ROOM_ASSIGNED, entry)
        self._publish(event)
        return AuthorityAssignment(
            incident_id=incident_id,
            authority_id=authority,
            status=IncidentStatus.ASSIGNED,
            method=AssignmentMethod.WAR_ROOM,
            assigned_at=now,
            road_segment_id=None if match is None else match.road_segment_id,
            resolved_reasons=resolved,
        )

    @staticmethod
    def _check_assignable(connection: Connection, authority_id: str) -> None:
        if not connection.execute(_AUTHORITY_EXISTS, {"id": authority_id}).scalar_one():
            raise RoutingInputInvalid("authority_id", f"Authority {authority_id} does not exist")
        try:
            status = routing_status(connection, authority_id)
        except AuthorityNotFound:  # pragma: no cover - checked above
            raise RoutingInputInvalid("authority_id", f"Authority {authority_id} does not exist") from None
        if status.blocked:
            labels = " and ".join(m.label for m in status.missing)
            raise RoutingInputInvalid(
                "authority_id", f"Assignment to {authority_id} is blocked until it configures the {labels}"
            )

    def triage_queue(
        self,
        principal: Principal,
        *,
        reason: TriageReason | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> RoutingTriageQueue:
        """Incidents in the routing part of the War_Room triage queue, oldest first."""
        if reason is not None and reason not in ROUTING_TRIAGE_REASONS:
            raise RoutingInputInvalid("reason", f'"{reason.value}" is not a routing triage reason')
        self._access.require(
            principal,
            Permission.INCIDENT_AUTHORITY_ASSIGN,
            ResourceRef(TRIAGE_QUEUE_RECORD_TYPE, "routing" if reason is None else reason.value),
        )
        reasons = _ROUTING_REASONS if reason is None else [reason.value]
        with self._factory() as session, session.begin():
            connection = session.connection()
            counts = {TriageReason(r): 0 for r in reasons}
            counts.update({TriageReason(r.reason): r.n for r in connection.execute(_QUEUE_COUNTS, {"reasons": reasons})})
            rows = connection.execute(_QUEUE, {"reasons": reasons, "limit": limit, "offset": offset}).all()
        items = tuple(
            RoutingTriageItem(
                incident_id=r.id,
                reason=TriageReason(r.reason),
                status=IncidentStatus(r.status),
                severity=_severity(r.severity),
                longitude=r.longitude,
                latitude=r.latitude,
                verified_at=r.verified_at,
                queued_at=r.queued_at,
                detail=r.detail,
            )
            for r in rows
        )
        return RoutingTriageQueue(counts=counts, items=items)

    # --- Report -----------------------------------------------------------------------------

    def auto_assignment_rate(self, principal: Principal, date_from: date, date_to: date) -> AutoAssignmentRateReport:
        """Auto-assignment rate per Authority and nationally for a verification date range (6.11).

        The range is inclusive, in SAST calendar dates. Per-Authority rows are limited to the
        Authorities the user's ``authority_dashboard:read`` grant covers.
        """
        permission = Permission.AUTHORITY_DASHBOARD_READ
        self._access.require(
            principal, permission, ResourceRef(AUTO_ASSIGNMENT_RATE_RECORD_TYPE, f"{date_from}..{date_to}")
        )
        if date_to < date_from:
            raise RoutingInputInvalid("date_to", "The end date must be on or after the start date")
        start = datetime.combine(date_from, time.min, SAST)
        end = datetime.combine(date_to + timedelta(days=1), time.min, SAST)
        visible = principal.authority_filter(permission)
        with self._factory() as session, session.begin():
            connection = session.connection()
            counts = {r.authority_id: r for r in connection.execute(_RATE, {"start": start, "end": end})}
            authority_ids = [a for a in connection.execute(_AUTHORITIES).scalars() if visible is None or a in visible]
        verified = sum(r.verified_count for r in counts.values())
        auto = sum(r.auto_assigned_count for r in counts.values())

        def rate(authority_id: str) -> AutoAssignmentRate:
            row = counts.get(authority_id)
            v, a = (0, 0) if row is None else (row.verified_count, row.auto_assigned_count)
            return AutoAssignmentRate(authority_id=authority_id, verified_count=v, auto_assigned_count=a, rate_pct=rate_pct(a, v))

        return AutoAssignmentRateReport(
            date_from=date_from,
            date_to=date_to,
            national=AutoAssignmentRate(
                authority_id=None, verified_count=verified, auto_assigned_count=auto, rate_pct=rate_pct(auto, verified)
            ),
            authorities=tuple(rate(a) for a in authority_ids),
        )

    # --- Events -----------------------------------------------------------------------------

    @staticmethod
    def _event(row: Row[Any], authority_id: str, cause: StatusChangeCause, entry: AuditEntry) -> IncidentStatusChanged:
        return IncidentStatusChanged(
            incident_id=row.id,
            previous_status=IncidentStatus(row.status),
            new_status=IncidentStatus.ASSIGNED,
            changed_at=entry.occurred_at,
            actor=entry.actor,
            cause=cause,
            audit_entry_id=entry.id,
            authority_id=authority_id,
            severity=_severity(row.severity),
        )

    def _publish(self, event: IncidentStatusChanged | None) -> None:
        """Publish after commit; the change is saved, so a publisher failure is only logged."""
        if event is None:
            return
        try:
            self.publisher.publish(event)
        except Exception:
            logger.exception("could not publish status change %s of Incident %s", event.event_id, event.incident_id)


def _queued_segment(items: Sequence[Row[Any]], authority_id: str) -> SegmentCandidate | None:
    """The nearest queued candidate segment owned by ``authority_id``, kept as the matched segment."""
    found: list[SegmentCandidate] = []
    for item in items:
        detail = item.detail or {}
        entries = list(detail.get("candidates", ()))
        if "road_segment_id" in detail:
            entries.append(detail)
        for c in entries:
            if c.get("owner_authority_id") == authority_id and c.get("road_segment_id"):
                found.append(SegmentCandidate(c["road_segment_id"], authority_id, float(c.get("distance_m", 0))))
    return min(found, key=lambda c: (c.distance_m, c.road_segment_id), default=None)


__all__ = [
    "AUTO_ASSIGNMENT_RATE_RECORD_TYPE",
    "INCIDENT_RECORD_TYPE",
    "ROUTING_ACTOR",
    "AuthorityAssignment",
    "AutoAssignmentRate",
    "AutoAssignmentRateReport",
    "IncidentNotFound",
    "IncidentNotInRoutingQueue",
    "RoutingError",
    "RoutingInputInvalid",
    "RoutingOutcome",
    "RoutingService",
    "RoutingSweepResult",
    "RoutingTriageItem",
    "RoutingTriageQueue",
    "WarRoomAssignmentRequest",
    "rate_pct",
]
