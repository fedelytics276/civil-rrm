"""Merge a Report into the nearest open Incident, or create a new Incident (Requirements 5.1-5.4).

:class:`DedupService` is the Reporting_Service's :data:`~roadfix_reporting.HandoffHandler`. It
runs inside the hand-off transaction, so the Incident, the Report link and the Audit_Log
entries commit together with the Report being marked handed off.

**Decision (5.1, 5.2).** An open Incident (received, verified, assigned or scheduled) is a merge
target when the distance from its location (the GPS location of its first Report) to the
Report's GPS location is at most *that Incident's* merge distance. The Report merges into the
nearest target, breaking exact distance ties toward the earliest-created Incident and then the
lowest id. With no target, a new Incident is created with status ``received`` at the Report's
location. Distances are geodesic metres (PostGIS ``geography``).

**Which merge distance applies.** The merge distance is configured per Authority, but an
Incident has no Authority until the Routing_Engine assigns one after verification. So each
candidate Incident brings its own merge distance:

1. the merge distance in the Incident's configuration snapshot, if one has been taken
   (Requirement 18.5);
2. otherwise, if the Incident has an owning Authority, that Authority's merge distance in force
   when the Incident was created;
3. otherwise (not yet routed) the Platform default, :data:`PLATFORM_MERGE_DISTANCE_M` (15 m).

A Report is never routed, so it has no merge distance of its own. Candidates are first found
within :data:`MAX_MERGE_DISTANCE_M` (100 m, the top of the allowed range), which bounds every
Incident's merge distance.

**Reporters (5.1, 5.2).** A Report carries its reporter (registered ``reporter_user_id`` or
OIDC ``reporter_subject``; none when anonymous). Linking the Report links its reporter, and
:func:`linked_reporters` lists an Incident's registered reporters for the Notification_Service.

**Linked-Report count (5.4).** ``incident.linked_report_count`` is maintained by the
``report_linked_count`` database trigger (Alembic revision ``0006``) whenever a Report's
``incident_id`` changes, so it always equals the number of Reports linked to the Incident.

**Idempotence (5.3).** Delivery from the intake queue is at least once. A Report that already
has an Incident is left as it is and reported as :attr:`DedupAction.ALREADY_LINKED`; no Audit_Log
entry is written and no assignment is triggered again.

**Concurrency.** Hand-offs run on several workers. Before deciding, a transaction takes
transaction-scoped advisory locks on the 3 x 3 block of :data:`LOCK_CELL_DEGREES` grid cells
around the Report (in ascending key order, so no deadlock). Cells are at least 100 m wide at
South African latitudes, so two Reports within 100 m of each other always share a cell lock and
are decided one after the other: the second sees the Incident the first created. The chosen
Incident's row is locked and re-checked as open before the merge.

**Audit (5.1, 16.1).** A new Incident writes a ``create`` entry on the Incident; a merge writes
a ``change`` entry on the Incident with the previous and new linked-Report count, the distance
and the merge distance applied. Either way a ``change`` entry on the Report records its new
Incident. All row locks are taken before the first Audit_Log write.

**Geographic assignment (1.4).** When an Incident is created, ``on_incident_created`` (for
example :meth:`roadfix_geo_io.assignment.tasks.AssignmentTasks.enqueue_assignment`) is called
once the hand-off commits. A lost message is caught by the assignment pending sweep.

The intake worker (:mod:`roadfix_dedup.tasks`) also passes each new Incident to the QA_Service
warranty rework linkage (11.7), whose sweep catches a lost call. Candidate_Incident conversion
(24.13) is added with the Fusion_Engine.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord
from roadfix_common.clock import Clock
from roadfix_common.config import RANGE_FIELDS, ConfigSnapshot, config_in_force
from roadfix_common.domain import OPEN_INCIDENT_STATUSES, IncidentStatus
from roadfix_reporting import REPORT_RECORD_TYPE, Handoff

Bind = Session | Connection

DEDUP_ACTOR = "dedup_service"
"""Audit_Log actor of automatic merges and Incident creation (a Platform component name)."""
INCIDENT_RECORD_TYPE = "incident"

_MERGE_FIELD = RANGE_FIELDS["merge_distance_m"]
PLATFORM_MERGE_DISTANCE_M = Decimal(_MERGE_FIELD.default if _MERGE_FIELD.default is not None else 15)
"""Merge distance of an Incident that has no Authority yet (Requirement 5.1 default)."""
MAX_MERGE_DISTANCE_M = Decimal(_MERGE_FIELD.maximum)
"""Largest merge distance an Authority may configure; bounds the candidate search."""

LOCK_CELL_DEGREES = 0.002
"""Advisory-lock grid cell size: about 222 m north-south and at least 150 m east-west up to 47 S."""
_MAX_DECISION_ATTEMPTS = 3

_OPEN_STATUSES = tuple(s.value for s in IncidentStatus if s in OPEN_INCIDENT_STATUSES)
_OPEN_IN = ", ".join(f"'{s}'" for s in _OPEN_STATUSES)


class DedupAction(StrEnum):
    CREATED = "created"
    MERGED = "merged"
    ALREADY_LINKED = "already linked"


@dataclass(frozen=True, slots=True)
class DedupOutcome:
    """What the Dedup_Service did with one Report."""

    report_id: UUID
    incident_id: UUID
    action: DedupAction
    linked_report_count: int
    distance_m: float | None = None
    """Merged: distance from the Report to the Incident location, in metres."""
    merge_distance_m: Decimal | None = None
    """Merged: the merge distance of the Incident that applied."""


@dataclass(frozen=True, slots=True)
class LinkedReporter:
    """A registered reporter linked to an Incident through one of its Reports."""

    user_id: UUID | None
    subject: str | None


class ReportNotFound(LookupError):
    """The Report handed off does not exist."""


class DedupConflict(RuntimeError):
    """Open Incidents kept closing during the decision; the hand-off is retried."""


# --- Merge distance -----------------------------------------------------------------------------


def merge_distance_of(
    bind: Bind,
    *,
    authority_id: str | None,
    created_at: datetime,
    config_snapshot: dict[str, Any] | None,
) -> Decimal:
    """The merge distance of an open Incident (see the module docstring for the order)."""
    if config_snapshot is not None:
        return ConfigSnapshot.model_validate(config_snapshot).merge_distance_m
    if authority_id is not None:
        return config_in_force(bind, authority_id, created_at).merge_distance_m
    return PLATFORM_MERGE_DISTANCE_M


@dataclass(frozen=True, slots=True)
class MergeTarget:
    incident_id: UUID
    distance_m: float
    merge_distance_m: Decimal


_CANDIDATES = text(
    "SELECT i.id, i.authority_id, i.created_at, i.config_snapshot,"
    " ST_Distance(i.location::geography, r.location::geography) AS distance_m"
    " FROM report r JOIN incident i"
    " ON ST_DWithin(i.location::geography, r.location::geography, :radius)"
    f" WHERE r.id = :report_id AND i.status IN ({_OPEN_IN})"
    " ORDER BY distance_m, i.created_at, i.id"
)


def nearest_merge_target(bind: Bind, report_id: UUID) -> MergeTarget | None:
    """The nearest open Incident within its own merge distance of the Report, if any."""
    rows = bind.execute(_CANDIDATES, {"report_id": report_id, "radius": float(MAX_MERGE_DISTANCE_M)}).all()
    for row in rows:
        merge_distance = merge_distance_of(
            bind, authority_id=row.authority_id, created_at=row.created_at, config_snapshot=row.config_snapshot
        )
        if row.distance_m <= float(merge_distance):
            return MergeTarget(row.id, float(row.distance_m), merge_distance)
    return None


def linked_reporters(bind: Bind, incident_id: UUID) -> list[LinkedReporter]:
    """The distinct registered reporters of an Incident's linked Reports (anonymous ones excluded)."""
    rows = bind.execute(
        text(
            "SELECT DISTINCT reporter_user_id, reporter_subject FROM report"
            " WHERE incident_id = :id AND (reporter_user_id IS NOT NULL OR reporter_subject IS NOT NULL)"
            " ORDER BY reporter_subject, reporter_user_id"
        ),
        {"id": incident_id},
    ).all()
    return [LinkedReporter(user_id=r.reporter_user_id, subject=r.reporter_subject) for r in rows]


# --- Locking ------------------------------------------------------------------------------------


def _cell_key(x: int, y: int) -> int:
    digest = hashlib.sha256(f"roadfix.dedup:{x}:{y}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def neighbourhood_lock_keys(longitude: float, latitude: float) -> list[int]:
    """Advisory-lock keys of the 3 x 3 grid cells around a point, in acquisition order."""
    cx = math.floor(longitude / LOCK_CELL_DEGREES)
    cy = math.floor(latitude / LOCK_CELL_DEGREES)
    return sorted({_cell_key(cx + dx, cy + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)})


def _lock_neighbourhood(bind: Bind, longitude: float, latitude: float) -> None:
    for key in neighbourhood_lock_keys(longitude, latitude):
        bind.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


# --- Service ------------------------------------------------------------------------------------


class DedupService:
    """Merges Reports into open Incidents or creates Incidents (Requirements 5.1-5.4)."""

    def __init__(
        self,
        audit: AuditLog,
        *,
        clock: Clock | None = None,
        on_incident_created: Callable[[UUID], object] | None = None,
    ) -> None:
        self._audit = audit
        self.clock = clock or audit.clock
        self._on_incident_created = on_incident_created

    def handle(self, handoff: Handoff) -> None:
        """:data:`~roadfix_reporting.HandoffHandler`: de-duplicate the handed-off Report."""
        outcome = self.deduplicate(handoff.session, handoff.report.report_id)
        callback = self._on_incident_created
        if outcome.action is DedupAction.CREATED and callback is not None:
            incident_id = outcome.incident_id
            handoff.after_commit(lambda: callback(incident_id))

    def deduplicate(self, session: Session, report_id: UUID) -> DedupOutcome:
        """Link the Report to an Incident in the caller's transaction and audit it.

        Call :meth:`handle` from the intake queue; this is the transaction-level step, used
        directly when the caller owns the transaction and triggers the assignment itself.
        """
        report = session.execute(
            text(
                "SELECT id, reference_number, incident_id, reporter_user_id, reporter_subject,"
                " ST_X(location) AS longitude, ST_Y(location) AS latitude FROM report WHERE id = :id FOR UPDATE"
            ),
            {"id": report_id},
        ).one_or_none()
        if report is None:
            raise ReportNotFound(f"Report {report_id} does not exist")
        if report.incident_id is not None:
            return DedupOutcome(
                report_id, report.incident_id, DedupAction.ALREADY_LINKED, self._count(session, report.incident_id)
            )

        _lock_neighbourhood(session, report.longitude, report.latitude)
        now = self.clock.now()
        for _ in range(_MAX_DECISION_ATTEMPTS):
            target = nearest_merge_target(session, report_id)
            if target is None:
                return self._create(session, report, now)
            if self._lock_open(session, target.incident_id):
                return self._merge(session, report, target, now)
            # The Incident closed after it was selected (for example a triage rejection): decide again.
        raise DedupConflict(f"open Incidents near Report {report_id} kept changing; retry the hand-off")

    # -- steps -----------------------------------------------------------------------------------

    @staticmethod
    def _lock_open(session: Session, incident_id: UUID) -> bool:
        status = session.execute(
            text("SELECT status FROM incident WHERE id = :id FOR UPDATE"), {"id": incident_id}
        ).scalar_one_or_none()
        return status is not None and IncidentStatus(status).is_open

    @staticmethod
    def _count(session: Session, incident_id: UUID) -> int:
        return session.execute(
            text("SELECT linked_report_count FROM incident WHERE id = :id"), {"id": incident_id}
        ).scalar_one()

    @staticmethod
    def _link(session: Session, report_id: UUID, incident_id: UUID) -> None:
        session.execute(
            text("UPDATE report SET incident_id = :incident WHERE id = :report"),
            {"incident": incident_id, "report": report_id},
        )

    def _create(self, session: Session, report: Any, now: datetime) -> DedupOutcome:
        incident_id = session.execute(
            text(
                "INSERT INTO incident (status, location, created_at, updated_at)"
                " SELECT :status, location, :now, :now FROM report WHERE id = :report RETURNING id"
            ),
            {"status": IncidentStatus.RECEIVED.value, "now": now, "report": report.id},
        ).scalar_one()
        self._link(session, report.id, incident_id)
        count = self._count(session, incident_id)
        self._audit.append(
            session,
            AuditRecord(
                actor=DEDUP_ACTOR,
                action_type=AuditActionType.CREATE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(incident_id),
                new_value={
                    "status": IncidentStatus.RECEIVED,
                    "location": {"longitude": report.longitude, "latitude": report.latitude},
                    "first_report_id": report.id,
                    "first_report_reference": report.reference_number,
                    "linked_report_count": count,
                },
            ),
        )
        self._audit_report_link(session, report, incident_id, DedupAction.CREATED)
        return DedupOutcome(report.id, incident_id, DedupAction.CREATED, count)

    def _merge(self, session: Session, report: Any, target: MergeTarget, now: datetime) -> DedupOutcome:
        previous = self._count(session, target.incident_id)
        self._link(session, report.id, target.incident_id)
        session.execute(text("UPDATE incident SET updated_at = :now WHERE id = :id"), {"now": now, "id": target.incident_id})
        count = self._count(session, target.incident_id)
        self._audit.append(
            session,
            AuditRecord(
                actor=DEDUP_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(target.incident_id),
                previous_value={"linked_report_count": previous},
                new_value={
                    "linked_report_count": count,
                    "merged_report_id": report.id,
                    "merged_report_reference": report.reference_number,
                    "reporter_user_id": report.reporter_user_id,
                    "reporter_subject": report.reporter_subject,
                    "distance_m": round(target.distance_m, 2),
                    "merge_distance_m": target.merge_distance_m,
                },
            ),
        )
        self._audit_report_link(session, report, target.incident_id, DedupAction.MERGED)
        return DedupOutcome(
            report.id, target.incident_id, DedupAction.MERGED, count, target.distance_m, target.merge_distance_m
        )

    def _audit_report_link(self, session: Session, report: Any, incident_id: UUID, action: DedupAction) -> None:
        self._audit.append(
            session,
            AuditRecord(
                actor=DEDUP_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=REPORT_RECORD_TYPE,
                record_id=str(report.id),
                previous_value={"incident_id": None},
                new_value={"incident_id": incident_id, "dedup": action},
            ),
        )
