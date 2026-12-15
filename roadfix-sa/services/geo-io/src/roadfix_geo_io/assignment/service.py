"""Incident geographic assignment, War_Room manual assignment and re-assignment (Requirements 1.4, 1.5, 1.7, 1.8).

:class:`GeographicAssignmentService` holds the logic; the Celery tasks in
:mod:`roadfix_geo_io.assignment.tasks` only call it, so everything here runs without a broker.

* :meth:`~GeographicAssignmentService.assign_incident` places a new Incident (the task is
  enqueued when the Incident is created); :meth:`~GeographicAssignmentService.assign_pending`
  is the catch-up sweep for Incidents whose task message was lost.
* :meth:`~GeographicAssignmentService.reassign_open_incidents` re-evaluates every open Incident
  decided against an older boundary version. Closed Incidents (any status that is not open)
  are never selected, so their assignment is left unchanged.
* :meth:`~GeographicAssignmentService.assign_manually` is the War_Room_Operator assignment of
  an unlocated Incident.

An unlocated Incident has an empty assignment, ``is_unlocated`` set and one open
``unlocated`` item in the War_Room triage queue; placing it resolves that item.

Every change of an Incident's assignment is written to the Audit_Log in the same transaction
(Requirement 16.1): actor (the War_Room_Operator, or :data:`ASSIGNMENT_ACTOR`), the Incident
id, and the previous and new Province, Municipality, Settlement_Area and unlocated flag. A
re-assignment that leaves the assignment as it was only records the new boundary version and
writes no entry (Requirement 1.8 audits the Incidents whose assignment changes).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import Field
from sqlalchemy import Connection, Row, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.domain import (
    OPEN_INCIDENT_STATUSES,
    DomainModel,
    GeographicLevel,
    IncidentStatus,
    MunicipalityType,
    SettlementArea,
    TriageReason,
)
from roadfix_geo_io.assignment.containment import (
    GeographicAssignment,
    UnlocatedCause,
    current_boundary_version,
    locate_incidents,
)

ASSIGNMENT_ACTOR = "geographic_assignment_job"
"""Audit_Log actor of automatic assignments (a Platform component name, Requirement 16.1)."""
INCIDENT_RECORD_TYPE = "incident"
TRIAGE_QUEUE_RECORD_TYPE = "triage_queue"
DEFAULT_BATCH_SIZE = 200

_OPEN_STATUSES = [s.value for s in IncidentStatus if s in OPEN_INCIDENT_STATUSES]
_ASSIGNABLE_TYPES = (MunicipalityType.METRO.value, MunicipalityType.LOCAL.value)


class AssignmentTrigger(StrEnum):
    """What caused an assignment; recorded on its Audit_Log entry."""

    CREATED = "incident created"
    BOUNDARY_LOAD = "boundary load"
    MANUAL = "war room assignment"


# --- Results and errors -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AssignmentOutcome:
    """What the job decided for one Incident."""

    incident_id: UUID
    assignment: GeographicAssignment
    boundary_version: int
    changed: bool


@dataclass(frozen=True, slots=True)
class SweepResult:
    """Incidents a sweep evaluated, and how many of their assignments changed."""

    evaluated: int = 0
    changed: int = 0
    unlocated: int = 0


class IncidentGeography(DomainModel):
    """An Incident's assignment as returned by the manual assignment endpoint."""

    incident_id: UUID
    province_id: str | None
    municipality_id: str | None
    settlement_area_id: str | None
    is_unlocated: bool


class ManualAssignmentRequest(DomainModel):
    """A War_Room_Operator's choice of Metro or Local Municipality and Settlement_Area (Requirement 1.7)."""

    municipality_id: str = Field(min_length=1, max_length=100)
    settlement_area_id: str = Field(min_length=1, max_length=100)


class UnlocatedQueueItem(DomainModel):
    incident_id: UUID
    status: IncidentStatus
    longitude: float
    latitude: float
    created_at: datetime
    queued_at: datetime
    cause: str | None = None
    candidate_municipality_ids: tuple[str, ...] = ()


class UnlocatedQueue(DomainModel):
    """The unlocated part of the War_Room triage queue, oldest first, with the total count (Requirement 1.6)."""

    unlocated_count: int
    items: tuple[UnlocatedQueueItem, ...]


class IncidentNotFound(LookupError):
    def __init__(self, incident_id: UUID) -> None:
        super().__init__(f"Incident {incident_id} does not exist")


class IncidentNotUnlocated(ValueError):
    def __init__(self, incident_id: UUID) -> None:
        super().__init__(f"Incident {incident_id} is not flagged unlocated")


class ManualAssignmentRejected(ValueError):
    """The chosen Geographic_Units are not a Metro/Local Municipality and one of its Settlement_Areas."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


# --- SQL ----------------------------------------------------------------------------------------

_INCIDENT_COLUMNS = (
    "id, status, authority_id, province_id, municipality_id, settlement_area_id, is_unlocated, geo_boundary_version"
)
_LOCK_INCIDENT = text(f"SELECT {_INCIDENT_COLUMNS} FROM incident WHERE id = :id FOR UPDATE")
_LOCK_PENDING = text(
    f"""
    SELECT {_INCIDENT_COLUMNS} FROM incident
    WHERE geo_boundary_version IS NULL
    ORDER BY created_at, id
    LIMIT :limit
    FOR UPDATE SKIP LOCKED
    """
)
_LOCK_STALE_OPEN = text(
    f"""
    SELECT {_INCIDENT_COLUMNS} FROM incident
    WHERE status = ANY(CAST(:open AS text[])) AND geo_boundary_version < :version
    ORDER BY geo_boundary_version, id
    LIMIT :limit
    FOR UPDATE SKIP LOCKED
    """
)
_UPDATE_INCIDENT = text(
    """
    UPDATE incident SET
        province_id = :province_id,
        municipality_id = :municipality_id,
        settlement_area_id = :settlement_area_id,
        is_unlocated = :is_unlocated,
        geo_boundary_version = :version,
        geo_assigned_at = :now,
        updated_at = CASE WHEN :changed THEN now() ELSE updated_at END
    WHERE id = :id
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
_RESOLVE = text(
    """
    UPDATE triage_queue_item SET resolved_at = :now, resolved_by = :actor
    WHERE incident_id = :id AND reason = :reason AND resolved_at IS NULL
    """
)
_SELECT_CHOICE = text(
    """
    SELECT m.id, m.level, m.parent_id, m.municipality_type, s.id AS settlement_area_id, s.settlement_area
    FROM geographic_unit m
    LEFT JOIN geographic_unit s ON s.id = :settlement_area_id AND s.parent_id = m.id
    WHERE m.id = :municipality_id
    """
)
_UNLOCATED_COUNT = text("SELECT count(*) FROM incident WHERE is_unlocated")
_UNLOCATED_QUEUE = text(
    """
    SELECT i.id, i.status, ST_X(i.location) AS longitude, ST_Y(i.location) AS latitude, i.created_at,
           q.queued_at, q.detail
    FROM triage_queue_item q JOIN incident i ON i.id = q.incident_id
    WHERE q.reason = :reason AND q.resolved_at IS NULL
    ORDER BY q.queued_at, q.id
    LIMIT :limit OFFSET :offset
    """
)


def _stored_units(row: Row[Any]) -> dict[str, Any]:
    return {
        "province_id": row.province_id,
        "municipality_id": row.municipality_id,
        "settlement_area_id": row.settlement_area_id,
        "is_unlocated": row.is_unlocated,
    }


def _triage_detail(assignment: GeographicAssignment) -> dict[str, Any]:
    return {
        "cause": None if assignment.unlocated_cause is None else assignment.unlocated_cause.value,
        "candidate_municipality_ids": list(assignment.candidate_municipality_ids),
    }


# --- Service ------------------------------------------------------------------------------------


class GeographicAssignmentService:
    """Places Incidents in the Geographic_Hierarchy by containment, and records every change."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._factory = factory
        self._access = access
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    # --- Automatic assignment ---------------------------------------------------------------

    def assign_incident(self, incident_id: UUID) -> AssignmentOutcome | None:
        """First assignment of a new Incident (Requirements 1.4, 1.5).

        Idempotent: returns ``None`` without changes if the Incident does not exist or was
        already assigned (by an earlier run or the pending sweep).
        """
        with self._factory() as session, session.begin():
            connection = session.connection()
            row = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
            if row is None or row.geo_boundary_version is not None:
                return None
            (outcome,) = self._apply(connection, [row], AssignmentTrigger.CREATED, audit_unchanged=True)
            return outcome

    def assign_pending(self) -> SweepResult:
        """Assign every Incident still waiting for its first assignment, in batches."""

        def pending(connection: Connection) -> Sequence[Row[Any]]:
            return connection.execute(_LOCK_PENDING, {"limit": self._batch_size}).all()

        return self._sweep(pending, AssignmentTrigger.CREATED, audit_unchanged=True)

    def reassign_open_incidents(self) -> SweepResult:
        """Re-assign open Incidents decided against an older boundary version (Requirement 1.8)."""

        def stale(connection: Connection) -> Sequence[Row[Any]]:
            version = current_boundary_version(connection)
            params = {"open": _OPEN_STATUSES, "version": version, "limit": self._batch_size}
            return connection.execute(_LOCK_STALE_OPEN, params).all()

        return self._sweep(stale, AssignmentTrigger.BOUNDARY_LOAD, audit_unchanged=False)

    def _sweep(
        self, select: Callable[[Connection], Sequence[Row[Any]]], trigger: str, *, audit_unchanged: bool
    ) -> SweepResult:
        evaluated = changed = unlocated = 0
        while True:
            with self._factory() as session, session.begin():
                connection = session.connection()
                rows = select(connection)
                if not rows:
                    break
                outcomes = self._apply(connection, rows, trigger, audit_unchanged=audit_unchanged)
            evaluated += len(outcomes)
            changed += sum(o.changed for o in outcomes)
            unlocated += sum(o.assignment.is_unlocated for o in outcomes)
            if len(rows) < self._batch_size:
                break
        return SweepResult(evaluated=evaluated, changed=changed, unlocated=unlocated)

    def _apply(
        self, connection: Connection, rows: Sequence[Row[Any]], trigger: str, *, audit_unchanged: bool
    ) -> list[AssignmentOutcome]:
        """Decide and store the assignment of locked ``rows``; audit each change."""
        located = locate_incidents(connection, [r.id for r in rows])
        now = self.audit.clock.now()
        outcomes = []
        for row in rows:
            assignment = located.assignment(row.id)
            previous, new = _stored_units(row), assignment.units()
            changed = previous != new
            connection.execute(
                _UPDATE_INCIDENT,
                {**new, "id": row.id, "version": located.boundary_version, "now": now, "changed": changed},
            )
            self._update_triage(connection, row.id, assignment, now, ASSIGNMENT_ACTOR)
            if changed or audit_unchanged:
                self.audit.append(
                    connection,
                    AuditRecord(
                        actor=ASSIGNMENT_ACTOR,
                        action_type=AuditActionType.CHANGE,
                        record_type=INCIDENT_RECORD_TYPE,
                        record_id=str(row.id),
                        previous_value=previous,
                        new_value={
                            **new,
                            "trigger": trigger,
                            "boundary_version": located.boundary_version,
                            "settlement_area": assignment.settlement_area,
                            "unlocated_cause": assignment.unlocated_cause,
                            "candidate_municipality_ids": list(assignment.candidate_municipality_ids),
                        },
                    ),
                )
            outcomes.append(AssignmentOutcome(row.id, assignment, located.boundary_version, changed))
        return outcomes

    @staticmethod
    def _update_triage(
        connection: Connection, incident_id: UUID, assignment: GeographicAssignment, now: datetime, actor: str
    ) -> None:
        if assignment.is_unlocated:
            connection.execute(
                _ENQUEUE,
                {
                    "id": incident_id,
                    "reason": TriageReason.UNLOCATED.value,
                    "detail": json.dumps(_triage_detail(assignment)),
                    "now": now,
                },
            )
        else:
            connection.execute(
                _RESOLVE, {"id": incident_id, "reason": TriageReason.UNLOCATED.value, "now": now, "actor": actor}
            )

    # --- War_Room ---------------------------------------------------------------------------

    def assign_manually(
        self, principal: Principal, incident_id: UUID, request: ManualAssignmentRequest
    ) -> IncidentGeography:
        """Assign an unlocated Incident to the chosen Municipality and Settlement_Area (Requirement 1.7).

        The Province is the Municipality's parent. Raises ``AccessDenied``,
        :class:`IncidentNotFound`, :class:`IncidentNotUnlocated`,
        :class:`ManualAssignmentRejected` or ``AuditWriteError``.
        """
        permission = Permission.INCIDENT_GEOGRAPHY_ASSIGN
        self._access.require(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id)))
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            row = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
            if row is None:
                raise IncidentNotFound(incident_id)
            scope = ResourceScope(authority_id=row.authority_id)
            self._access.authorize(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id), scope))
            if not row.is_unlocated:
                raise IncidentNotUnlocated(incident_id)
            assignment = self._manual_choice(connection, request)
            version = current_boundary_version(connection)
            now = self.audit.clock.now()
            previous, new = _stored_units(row), assignment.units()
            connection.execute(
                _UPDATE_INCIDENT, {**new, "id": incident_id, "version": version, "now": now, "changed": True}
            )
            self._update_triage(connection, incident_id, assignment, now, principal.subject)
            tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CHANGE,
                    record_type=INCIDENT_RECORD_TYPE,
                    record_id=str(incident_id),
                    previous_value=previous,
                    new_value={
                        **new,
                        "trigger": AssignmentTrigger.MANUAL,
                        "settlement_area": assignment.settlement_area,
                        "boundary_version": version,
                    },
                )
            )
        return IncidentGeography(incident_id=incident_id, **new)

    @staticmethod
    def _manual_choice(connection: Connection, request: ManualAssignmentRequest) -> GeographicAssignment:
        choice = connection.execute(
            _SELECT_CHOICE,
            {"municipality_id": request.municipality_id, "settlement_area_id": request.settlement_area_id},
        ).one_or_none()
        if choice is None:
            raise ManualAssignmentRejected("municipality_id", "no such Geographic_Unit")
        if choice.level != GeographicLevel.MUNICIPALITY.value or choice.municipality_type not in _ASSIGNABLE_TYPES:
            raise ManualAssignmentRejected("municipality_id", "must be a Metro or Local Municipality")
        if choice.settlement_area_id is None:
            raise ManualAssignmentRejected(
                "settlement_area_id", f"must be an Urban or Rural Settlement_Area of {request.municipality_id}"
            )
        return GeographicAssignment(
            province_id=choice.parent_id,
            municipality_id=choice.id,
            settlement_area_id=choice.settlement_area_id,
            settlement_area=SettlementArea(choice.settlement_area),
        )

    def unlocated_queue(self, principal: Principal, *, limit: int = 100, offset: int = 0) -> UnlocatedQueue:
        """Unlocated Incidents in the War_Room triage queue, oldest first (Requirements 1.5, 1.6)."""
        self._access.require(
            principal, Permission.INCIDENT_GEOGRAPHY_ASSIGN, ResourceRef(TRIAGE_QUEUE_RECORD_TYPE, TriageReason.UNLOCATED.value)
        )
        with self._factory() as session, session.begin():
            connection = session.connection()
            count = connection.execute(_UNLOCATED_COUNT).scalar_one()
            rows = connection.execute(
                _UNLOCATED_QUEUE, {"reason": TriageReason.UNLOCATED.value, "limit": limit, "offset": offset}
            ).all()
        items = tuple(
            UnlocatedQueueItem(
                incident_id=r.id,
                status=r.status,
                longitude=r.longitude,
                latitude=r.latitude,
                created_at=r.created_at,
                queued_at=r.queued_at,
                cause=r.detail.get("cause"),
                candidate_municipality_ids=tuple(r.detail.get("candidate_municipality_ids", ())),
            )
            for r in rows
        )
        return UnlocatedQueue(unlocated_count=count, items=items)


__all__ = [
    "ASSIGNMENT_ACTOR",
    "INCIDENT_RECORD_TYPE",
    "AssignmentOutcome",
    "AssignmentTrigger",
    "GeographicAssignmentService",
    "IncidentGeography",
    "IncidentNotFound",
    "IncidentNotUnlocated",
    "ManualAssignmentRejected",
    "ManualAssignmentRequest",
    "SweepResult",
    "UnlocatedCause",
    "UnlocatedQueue",
    "UnlocatedQueueItem",
]
