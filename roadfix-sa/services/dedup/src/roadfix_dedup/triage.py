"""Triage_Officer verification, rejection and merge of Incidents (Requirements 5.5-5.9).

:class:`TriageService` holds the logic and :func:`create_triage_router` exposes it:

* ``POST /incidents/{incident_id}/verify`` with ``{"severity": "Low" | "Medium" | "High" | "Critical"}``:
  a ``received`` Incident becomes ``verified`` with that Severity (5.6).
* ``POST /incidents/{incident_id}/reject`` with ``{"reason": "not a pothole" | "duplicate" |
  "private property"}``: the Incident becomes ``rejected`` with that reason and keeps every
  linked Report (5.5).
* ``POST /incidents/merge`` with ``{"incident_ids": [a, b], "surviving_incident_id": a}``: every
  Report of ``b`` (and so every reporter) is linked to ``a``, and ``b`` becomes ``rejected``
  with reason ``duplicate`` (5.7).
* ``GET /triage/incidents?authority_id=&limit=&offset=``: the ``received`` Incidents in one
  Authority's triage scope (below), earliest reported first, for the triage portal page.

**Errors.** A missing or invalid Severity or rejection reason, or a malformed merge request, is
refused with 422 ``{"field": ..., "message": ...}`` before any record is read, so the Incident
status is unchanged (5.8, 5.9). 404 for an unknown Incident, 409 when the Incident's status
does not allow the action, 403 outside the user's role or Authority, 503 when the Audit_Log
entry cannot be written (nothing is changed, Requirement 16.6).

**Which statuses allow which action.** Verification applies to ``received`` Incidents only.
Rejection, and being merged away as the duplicate, apply to Incidents in
:data:`TRIAGE_REJECTABLE_STATUSES` (received, verified, assigned): once an Incident is
``scheduled`` it is on a Work_Order and is no longer a triage decision. The surviving Incident
of a merge may be in any open status; its status, Severity, location and assignment are kept.

**Authority scope of an Incident in triage (Requirement 17.2).** Triage_Officer permissions are
limited to the Incidents of the officer's own Authority. An Incident belongs to:

1. its assigned Authority (``incident.authority_id``), once the Routing_Engine or the War_Room
   has assigned one;
2. before that, its *triage Authority*: the Authority whose jurisdiction
   (``authority.geographic_unit_id``) is the closest Geographic_Unit containing the Incident's
   assigned Municipality, in this order: the Metro or Local Municipality itself, its District
   Municipality, its Province, the nation. Ties at one level go to the lowest Authority id.
   So a received Incident in a Local Municipality is triaged by that municipality, falling back
   to the District, then the provincial roads department, then SANRAL where no closer Authority
   is registered;
3. no Authority while the geographic assignment is pending or the Incident is flagged
   unlocated. Only cross-Authority roles would then be allowed, and none of them holds the
   triage permissions, so the Incident is triaged after the War_Room places it (1.7).

The rule only reads assignments that already exist, gives every Incident at most one Authority
(as :class:`~roadfix_common.auth.ResourceScope` expects), and hands the Incident to the
Routing_Engine's choice from verification on. :func:`triage_authority` computes it; the
remote verification queue and list endpoints should use it too.

**Audit (5.5-5.7, 16.1).** Each change writes Audit_Log entries in the same transaction, with
the Triage_Officer's account as actor: a ``change`` entry on the Incident with its previous and
new status and the Severity or reason; for a merge, one entry on each Incident and one per
re-linked Report. Denied attempts are recorded by :class:`~roadfix_common.auth.AccessControl`.

**Status-change events.** After commit, each status change is published as an
:class:`~roadfix_common.events.IncidentStatusChanged` to the injected
:class:`~roadfix_common.events.StatusChangePublisher`. The Routing_Engine subscribes to
``verified`` events and the Notification_Service sends the rejection reason to each linked
registered reporter (:func:`~roadfix_dedup.linked_reporters`) from ``rejected`` events. A
merge changes only the duplicate's status, so it publishes one event naming the surviving
Incident.

**Concurrency.** Incident rows are locked ``FOR UPDATE`` (both, in id order, for a merge) before
the status is checked. A Dedup_Service merge into an Incident that is rejected meanwhile finds
it closed and decides again (see :mod:`roadfix_dedup.service`). The ``report_linked_count``
trigger keeps both linked-Report counts exact (5.4).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import Connection, Row, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import (
    AuditActionType,
    AuditedTransaction,
    AuditEntry,
    AuditLog,
    AuditRecord,
    AuditWriteError,
    audited_transaction,
)
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.domain import (
    INCIDENT_REJECTION_REASONS,
    OPEN_INCIDENT_STATUSES,
    DomainModel,
    GeographicLevel,
    IncidentRejection,
    IncidentStatus,
    RejectionReason,
    Severity,
    SeverityGrading,
)
from roadfix_common.events import (
    IncidentStatusChanged,
    InMemoryStatusChangeBus,
    StatusChangeCause,
    StatusChangePublisher,
)
from roadfix_dedup.service import INCIDENT_RECORD_TYPE
from roadfix_reporting import REPORT_RECORD_TYPE

logger = logging.getLogger(__name__)

Bind = Session | Connection

TRIAGE_REJECTABLE_STATUSES: frozenset[IncidentStatus] = frozenset(
    {IncidentStatus.RECEIVED, IncidentStatus.VERIFIED, IncidentStatus.ASSIGNED}
)
"""Statuses from which a Triage_Officer may reject an Incident or merge it away as a duplicate."""



def _choices(values: Sequence[str]) -> str:
    return f"{', '.join(values[:-1])} or {values[-1]}"


_SEVERITY_CHOICES = _choices([s.value for s in Severity])
_REASON_CHOICES = _choices([f'"{r.value}"' for r in RejectionReason if r in INCIDENT_REJECTION_REASONS])


# --- Errors -------------------------------------------------------------------------------------


class TriageError(Exception):
    """Base of the triage refusals."""


class IncidentNotFound(TriageError, LookupError):
    def __init__(self, incident_id: UUID) -> None:
        super().__init__(f"Incident {incident_id} does not exist")
        self.incident_id = incident_id


class TriageInputInvalid(TriageError, ValueError):
    """A missing or invalid value in the request; nothing was read or changed."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


class TriageStateConflict(TriageError):
    """The Incident's status does not allow the action; nothing was changed."""

    def __init__(self, incident_id: UUID, current: IncidentStatus, action: str) -> None:
        super().__init__(f"Incident {incident_id} is {current.value} and cannot be {action}")
        self.incident_id = incident_id
        self.status = current


# --- Requests and results -----------------------------------------------------------------------


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VerifyIncidentRequest(_Request):
    """Verification with a Severity; validated by :class:`TriageService` (Requirement 5.9)."""

    severity: str | None = None


class RejectIncidentRequest(_Request):
    """Rejection with a reason; validated by :class:`TriageService` (Requirement 5.8)."""

    reason: str | None = None


class MergeIncidentsRequest(_Request):
    """The two Incidents to merge and the one that survives (Requirement 5.7)."""

    incident_ids: list[UUID] | None = None
    surviving_incident_id: UUID | None = None


class IncidentTriageOutcome(DomainModel):
    incident_id: UUID
    previous_status: IncidentStatus
    status: IncidentStatus
    severity: Severity | None
    rejection_reason: RejectionReason | None
    linked_report_count: int


class IncidentMergeOutcome(DomainModel):
    surviving_incident_id: UUID
    duplicate_incident_id: UUID
    surviving_status: IncidentStatus
    linked_report_count: int
    """Reports now linked to the surviving Incident."""
    moved_report_ids: tuple[UUID, ...]


class TriageQueueItem(DomainModel):
    """One ``received`` Incident awaiting a triage decision."""

    incident_id: UUID
    reference_number: str
    """Reference number of the Incident's first Report (the Incident id when it has none)."""
    status: IncidentStatus
    linked_report_count: int
    reported_at: datetime
    longitude: float
    latitude: float
    municipality_id: str | None
    settlement_area_id: str | None


class TriageIncidentQueue(DomainModel):
    """The ``received`` Incidents of one Authority's triage scope, earliest reported first."""

    authority_id: str
    total: int
    items: tuple[TriageQueueItem, ...]


# --- Validation ---------------------------------------------------------------------------------


def parse_severity(value: object) -> Severity:
    """The Severity of a verification, or :class:`TriageInputInvalid` (Requirement 5.9)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise TriageInputInvalid("severity", f"Severity is required: choose {_SEVERITY_CHOICES}")
    try:
        return SeverityGrading.model_validate({"severity": value}).severity
    except ValidationError:
        raise TriageInputInvalid(
            "severity", f"{value!r} is not a valid Severity: choose {_SEVERITY_CHOICES}"
        ) from None


def parse_rejection_reason(value: object) -> RejectionReason:
    """The reason of an Incident rejection, or :class:`TriageInputInvalid` (Requirement 5.8)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise TriageInputInvalid("reason", f"A rejection reason is required: choose {_REASON_CHOICES}")
    try:
        return IncidentRejection.model_validate({"reason": value}).reason
    except ValidationError:
        raise TriageInputInvalid(
            "reason", f"{value!r} is not a valid rejection reason for an Incident: choose {_REASON_CHOICES}"
        ) from None


def parse_merge(incident_ids: Sequence[UUID] | None, surviving_incident_id: UUID | None) -> tuple[UUID, UUID]:
    """``(surviving, duplicate)`` of a merge request, or :class:`TriageInputInvalid`."""
    if not incident_ids:
        raise TriageInputInvalid("incident_ids", "The two Incidents to merge are required")
    if len(incident_ids) != 2:
        raise TriageInputInvalid("incident_ids", "Exactly two Incidents must be given")
    first, second = incident_ids
    if first == second:
        raise TriageInputInvalid("incident_ids", "The two Incidents must be different")
    if surviving_incident_id is None:
        raise TriageInputInvalid("surviving_incident_id", "Select the surviving Incident")
    if surviving_incident_id not in (first, second):
        raise TriageInputInvalid("surviving_incident_id", "The surviving Incident must be one of the two Incidents")
    return surviving_incident_id, second if surviving_incident_id == first else first


# --- Authority scope ----------------------------------------------------------------------------

_JURISDICTION_AUTHORITY = text(
    f"""
    SELECT a.id
    FROM geographic_closure c
    JOIN geographic_unit g ON g.id = c.ancestor_id
    JOIN authority a ON a.geographic_unit_id = c.ancestor_id
    WHERE c.descendant_id = :municipality_id
    ORDER BY CASE
                 WHEN c.depth = 0 THEN 0
                 WHEN g.level = '{GeographicLevel.MUNICIPALITY.value}' THEN 1
                 WHEN g.level = '{GeographicLevel.PROVINCE.value}' THEN 2
                 ELSE 3
             END,
             a.id
    LIMIT 1
    """
)


# The same rule as ``_JURISDICTION_AUTHORITY``, evaluated per row for the triage queue.
_QUEUE_FROM = f"""
    FROM incident i
    CROSS JOIN LATERAL (
        SELECT COALESCE(
            i.authority_id,
            (SELECT a.id
             FROM geographic_closure c
             JOIN geographic_unit g ON g.id = c.ancestor_id
             JOIN authority a ON a.geographic_unit_id = c.ancestor_id
             WHERE c.descendant_id = i.municipality_id
             ORDER BY CASE
                          WHEN c.depth = 0 THEN 0
                          WHEN g.level = '{GeographicLevel.MUNICIPALITY.value}' THEN 1
                          WHEN g.level = '{GeographicLevel.PROVINCE.value}' THEN 2
                          ELSE 3
                      END,
                      a.id
             LIMIT 1)
        ) AS authority_id
    ) t
    WHERE i.status = '{IncidentStatus.RECEIVED.value}' AND t.authority_id = :authority_id
"""
_REPORTED_AT = "LEAST(i.created_at, (SELECT min(r.received_at) FROM report r WHERE r.incident_id = i.id))"
_QUEUE_COUNT = text(f"SELECT count(*) {_QUEUE_FROM}")
_QUEUE = text(
    f"""
    SELECT i.id, i.status, i.linked_report_count, i.municipality_id, i.settlement_area_id,
           ST_X(i.location) AS longitude, ST_Y(i.location) AS latitude,
           {_REPORTED_AT} AS reported_at,
           COALESCE(
               (SELECT p.reference_number FROM report p WHERE p.incident_id = i.id
                ORDER BY p.submitted_at, p.id LIMIT 1),
               CAST(i.id AS text)
           ) AS reference_number
    {_QUEUE_FROM}
    ORDER BY reported_at ASC, i.id ASC
    LIMIT :limit OFFSET :offset
    """
)

MAX_QUEUE_LIMIT = 500


def triage_authority(bind: Bind, *, authority_id: str | None, municipality_id: str | None) -> str | None:
    """The Authority an Incident belongs to for triage (see the module docstring)."""
    if authority_id is not None:
        return authority_id
    if municipality_id is None:
        return None
    return bind.execute(_JURISDICTION_AUTHORITY, {"municipality_id": municipality_id}).scalar_one_or_none()


# --- Service ------------------------------------------------------------------------------------

_INCIDENT_COLUMNS = "id, status, severity, rejection_reason, authority_id, municipality_id, linked_report_count"
_LOCK_INCIDENT = text(f"SELECT {_INCIDENT_COLUMNS} FROM incident WHERE id = :id FOR UPDATE")
_LOCK_INCIDENTS = text(
    f"SELECT {_INCIDENT_COLUMNS} FROM incident WHERE id IN (:a, :b) ORDER BY id FOR UPDATE"
)


@dataclass(frozen=True, slots=True)
class _Locked:
    row: Row[Any]
    authority_id: str | None

    @property
    def status(self) -> IncidentStatus:
        return IncidentStatus(self.row.status)


class TriageService:
    """Verifies, rejects and merges Incidents for Triage_Officers (Requirements 5.5-5.9)."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        publisher: StatusChangePublisher | None = None,
    ) -> None:
        self._factory = factory
        self._access = access
        self.publisher: StatusChangePublisher = publisher if publisher is not None else InMemoryStatusChangeBus()

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    # -- queue -----------------------------------------------------------------------------------

    def queue(
        self, principal: Principal, *, authority_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> TriageIncidentQueue:
        """The ``received`` Incidents a Triage_Officer of the Authority can verify, reject or merge.

        The Authority is ``authority_id`` (authorised), else the caller's only Authority. Incidents
        belong to the Authority by :func:`triage_authority`, so the list holds exactly the Incidents
        :meth:`verify` would allow; unlocated and not yet assigned Incidents are in no list.
        """
        permission = Permission.INCIDENT_VERIFY
        resource = ResourceRef(INCIDENT_RECORD_TYPE, authority_id or "triage-queue")
        self._access.require(principal, permission, resource)
        if authority_id is not None:
            scoped = ResourceRef(resource.record_type, resource.record_id, ResourceScope(authority_id=authority_id))
            self._access.authorize(principal, permission, scoped)
            authority = authority_id
        else:
            visible = principal.authority_filter(permission)
            if visible is None or len(visible) != 1:
                raise TriageInputInvalid("authority_id", "Name the Authority whose triage queue to show")
            authority = next(iter(visible))
        if not 1 <= limit <= MAX_QUEUE_LIMIT:
            raise TriageInputInvalid("limit", f"The limit must be from 1 to {MAX_QUEUE_LIMIT}")
        if offset < 0:
            raise TriageInputInvalid("offset", "The offset must be 0 or more")
        with self._factory() as session, session.begin():
            connection = session.connection()
            total = connection.execute(_QUEUE_COUNT, {"authority_id": authority}).scalar_one()
            rows = connection.execute(_QUEUE, {"authority_id": authority, "limit": limit, "offset": offset}).all()
        return TriageIncidentQueue(
            authority_id=authority,
            total=total,
            items=tuple(
                TriageQueueItem(
                    incident_id=r.id,
                    reference_number=r.reference_number,
                    status=IncidentStatus(r.status),
                    linked_report_count=r.linked_report_count,
                    reported_at=r.reported_at,
                    longitude=r.longitude,
                    latitude=r.latitude,
                    municipality_id=r.municipality_id,
                    settlement_area_id=r.settlement_area_id,
                )
                for r in rows
            ),
        )

    # -- verify ----------------------------------------------------------------------------------

    def verify(self, principal: Principal, incident_id: UUID, severity: object) -> IncidentTriageOutcome:
        """Set a ``received`` Incident to ``verified`` with ``severity`` (Requirements 5.6, 5.9)."""
        permission = Permission.INCIDENT_VERIFY
        self._access.require(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id)))
        grade = parse_severity(severity)
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            incident = self._lock(connection, principal, permission, incident_id)
            if incident.status is not IncidentStatus.RECEIVED:
                raise TriageStateConflict(incident_id, incident.status, "verified")
            now = self.audit.clock.now()
            connection.execute(
                text(
                    "UPDATE incident SET status = :status, severity = :severity, verified_at = :now, updated_at = :now"
                    " WHERE id = :id"
                ),
                {"status": IncidentStatus.VERIFIED.value, "severity": grade.value, "now": now, "id": incident_id},
            )
            entry = tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CHANGE,
                    record_type=INCIDENT_RECORD_TYPE,
                    record_id=str(incident_id),
                    previous_value={"status": incident.status, "severity": incident.row.severity},
                    new_value={
                        "status": IncidentStatus.VERIFIED,
                        "severity": grade,
                        "verified_at": now,
                        "triage": StatusChangeCause.VERIFIED,
                    },
                )
            )
            event = self._event(incident, IncidentStatus.VERIFIED, StatusChangeCause.VERIFIED, entry, severity=grade)
        self._publish(event)
        return IncidentTriageOutcome(
            incident_id=incident_id,
            previous_status=incident.status,
            status=IncidentStatus.VERIFIED,
            severity=grade,
            rejection_reason=None,
            linked_report_count=incident.row.linked_report_count,
        )

    # -- reject ----------------------------------------------------------------------------------

    def reject(self, principal: Principal, incident_id: UUID, reason: object) -> IncidentTriageOutcome:
        """Set an Incident to ``rejected`` with ``reason``, keeping its Reports (Requirements 5.5, 5.8)."""
        permission = Permission.INCIDENT_REJECT
        self._access.require(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id)))
        rejection = parse_rejection_reason(reason)
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            incident = self._lock(connection, principal, permission, incident_id)
            if incident.status not in TRIAGE_REJECTABLE_STATUSES:
                raise TriageStateConflict(incident_id, incident.status, "rejected")
            entry = self._set_rejected(tx, connection, principal, incident, rejection, StatusChangeCause.REJECTED)
            event = self._event(
                incident, IncidentStatus.REJECTED, StatusChangeCause.REJECTED, entry, rejection_reason=rejection
            )
        self._publish(event)
        return IncidentTriageOutcome(
            incident_id=incident_id,
            previous_status=incident.status,
            status=IncidentStatus.REJECTED,
            severity=None if incident.row.severity is None else Severity(incident.row.severity),
            rejection_reason=rejection,
            linked_report_count=incident.row.linked_report_count,
        )

    # -- merge -----------------------------------------------------------------------------------

    def merge(
        self,
        principal: Principal,
        incident_ids: Sequence[UUID] | None,
        surviving_incident_id: UUID | None,
    ) -> IncidentMergeOutcome:
        """Link every Report of the duplicate to the surviving Incident and reject the duplicate (5.7)."""
        permission = Permission.INCIDENT_MERGE
        record_id = ",".join(str(i) for i in incident_ids or ())[:255] or "merge"
        self._access.require(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, record_id))
        surviving_id, duplicate_id = parse_merge(incident_ids, surviving_incident_id)
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            rows = {r.id: r for r in connection.execute(_LOCK_INCIDENTS, {"a": surviving_id, "b": duplicate_id})}
            locked: dict[UUID, _Locked] = {}
            for incident_id in sorted((surviving_id, duplicate_id)):
                row = rows.get(incident_id)
                if row is None:
                    raise IncidentNotFound(incident_id)
                locked[incident_id] = self._authorize(connection, principal, permission, row)
            survivor, duplicate = locked[surviving_id], locked[duplicate_id]
            if duplicate.status not in TRIAGE_REJECTABLE_STATUSES:
                raise TriageStateConflict(duplicate_id, duplicate.status, "merged as a duplicate")
            if survivor.status not in OPEN_INCIDENT_STATUSES:
                raise TriageStateConflict(surviving_id, survivor.status, "the surviving Incident")

            reports = connection.execute(
                text(
                    "SELECT id, reference_number, reporter_user_id, reporter_subject FROM report"
                    " WHERE incident_id = :id ORDER BY received_at, id FOR UPDATE"
                ),
                {"id": duplicate_id},
            ).all()
            moved = tuple(r.id for r in reports)
            now = self.audit.clock.now()
            connection.execute(
                text("UPDATE report SET incident_id = :to WHERE incident_id = :from"),
                {"to": surviving_id, "from": duplicate_id},
            )
            connection.execute(text("UPDATE incident SET updated_at = :now WHERE id = :id"), {"now": now, "id": surviving_id})
            survivor_count = self._count(connection, surviving_id)
            tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CHANGE,
                    record_type=INCIDENT_RECORD_TYPE,
                    record_id=str(surviving_id),
                    previous_value={"linked_report_count": survivor.row.linked_report_count},
                    new_value={
                        "linked_report_count": survivor_count,
                        "triage": "merge survivor",
                        "merged_incident_id": duplicate_id,
                        "moved_report_ids": list(moved),
                        "moved_reporters": [
                            {"user_id": r.reporter_user_id, "subject": r.reporter_subject}
                            for r in reports
                            if r.reporter_user_id is not None or r.reporter_subject is not None
                        ],
                    },
                )
            )
            entry = self._set_rejected(
                tx,
                connection,
                principal,
                duplicate,
                RejectionReason.DUPLICATE,
                StatusChangeCause.MERGED,
                extra={"surviving_incident_id": surviving_id, "moved_report_ids": list(moved)},
            )
            for report in reports:
                tx.record(
                    AuditRecord(
                        actor=principal.subject,
                        action_type=AuditActionType.CHANGE,
                        record_type=REPORT_RECORD_TYPE,
                        record_id=str(report.id),
                        previous_value={"incident_id": duplicate_id},
                        new_value={"incident_id": surviving_id, "triage": "merged"},
                    )
                )
            event = self._event(
                duplicate,
                IncidentStatus.REJECTED,
                StatusChangeCause.MERGED,
                entry,
                rejection_reason=RejectionReason.DUPLICATE,
                surviving_incident_id=surviving_id,
            )
        self._publish(event)
        return IncidentMergeOutcome(
            surviving_incident_id=surviving_id,
            duplicate_incident_id=duplicate_id,
            surviving_status=survivor.status,
            linked_report_count=survivor_count,
            moved_report_ids=moved,
        )

    # -- steps -----------------------------------------------------------------------------------

    def _lock(self, connection: Connection, principal: Principal, permission: Permission, incident_id: UUID) -> _Locked:
        row = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
        if row is None:
            raise IncidentNotFound(incident_id)
        return self._authorize(connection, principal, permission, row)

    def _authorize(self, connection: Connection, principal: Principal, permission: Permission, row: Row[Any]) -> _Locked:
        authority = triage_authority(connection, authority_id=row.authority_id, municipality_id=row.municipality_id)
        scope = ResourceScope(authority_id=authority)
        self._access.authorize(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(row.id), scope))
        return _Locked(row, authority)

    @staticmethod
    def _count(connection: Connection, incident_id: UUID) -> int:
        return connection.execute(
            text("SELECT linked_report_count FROM incident WHERE id = :id"), {"id": incident_id}
        ).scalar_one()

    def _set_rejected(
        self,
        tx: AuditedTransaction,
        connection: Connection,
        principal: Principal,
        incident: _Locked,
        reason: RejectionReason,
        cause: StatusChangeCause,
        *,
        extra: dict[str, Any] | None = None,
    ) -> AuditEntry:
        now = self.audit.clock.now()
        connection.execute(
            text("UPDATE incident SET status = :status, rejection_reason = :reason, updated_at = :now WHERE id = :id"),
            {"status": IncidentStatus.REJECTED.value, "reason": reason.value, "now": now, "id": incident.row.id},
        )
        return tx.record(
            AuditRecord(
                actor=principal.subject,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(incident.row.id),
                previous_value={"status": incident.status, "rejection_reason": None},
                new_value={
                    "status": IncidentStatus.REJECTED,
                    "rejection_reason": reason,
                    "linked_report_count": self._count(connection, incident.row.id),
                    "triage": cause,
                    **(extra or {}),
                },
            )
        )

    @staticmethod
    def _event(
        incident: _Locked,
        new_status: IncidentStatus,
        cause: StatusChangeCause,
        entry: AuditEntry,
        **fields: Any,
    ) -> IncidentStatusChanged:
        return IncidentStatusChanged(
            incident_id=incident.row.id,
            previous_status=incident.status,
            new_status=new_status,
            changed_at=entry.occurred_at,
            actor=entry.actor,
            cause=cause,
            audit_entry_id=entry.id,
            authority_id=incident.row.authority_id,
            **fields,
        )

    def _publish(self, event: IncidentStatusChanged) -> None:
        """Publish after commit; the change is saved, so a publisher failure is only logged."""
        try:
            self.publisher.publish(event)
        except Exception:
            logger.exception("could not publish status change %s of Incident %s", event.event_id, event.incident_id)


# --- API ----------------------------------------------------------------------------------------

_UNPROCESSABLE = 422


def create_triage_router(service: TriageService, *, current_principal: Any) -> APIRouter:
    """Triage endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`."""
    router = APIRouter(tags=["triage"])

    def _call(action: Any) -> Any:
        try:
            return action()
        except TriageInputInvalid as exc:
            raise HTTPException(status_code=_UNPROCESSABLE, detail={"field": exc.field, "message": exc.message}) from exc
        except IncidentNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except TriageStateConflict as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except AuditWriteError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    @router.get(
        "/triage/incidents",
        response_model=TriageIncidentQueue,
        summary="Received Incidents awaiting triage in one Authority's scope",
    )
    def triage_queue(
        authority_id: str | None = Query(None, min_length=1, max_length=100),
        limit: int = Query(100, ge=1, le=MAX_QUEUE_LIMIT),
        offset: int = Query(0, ge=0),
        principal: Principal = Depends(current_principal),
    ) -> TriageIncidentQueue:
        return _call(lambda: service.queue(principal, authority_id=authority_id, limit=limit, offset=offset))

    @router.post(
        "/incidents/merge",
        response_model=IncidentMergeOutcome,
        summary="Merge two Incidents into the selected surviving Incident",
    )
    def merge_incidents(
        body: MergeIncidentsRequest, principal: Principal = Depends(current_principal)
    ) -> IncidentMergeOutcome:
        return _call(lambda: service.merge(principal, body.incident_ids, body.surviving_incident_id))

    @router.post(
        "/incidents/{incident_id}/verify",
        response_model=IncidentTriageOutcome,
        summary="Verify a received Incident and grade its Severity",
    )
    def verify_incident(
        incident_id: UUID, body: VerifyIncidentRequest, principal: Principal = Depends(current_principal)
    ) -> IncidentTriageOutcome:
        return _call(lambda: service.verify(principal, incident_id, body.severity))

    @router.post(
        "/incidents/{incident_id}/reject",
        response_model=IncidentTriageOutcome,
        summary="Reject an Incident with a reason",
    )
    def reject_incident(
        incident_id: UUID, body: RejectIncidentRequest, principal: Principal = Depends(current_principal)
    ) -> IncidentTriageOutcome:
        return _call(lambda: service.reject(principal, incident_id, body.reason))

    return router


__all__ = [
    "MAX_QUEUE_LIMIT",
    "TRIAGE_REJECTABLE_STATUSES",
    "IncidentMergeOutcome",
    "IncidentNotFound",
    "IncidentTriageOutcome",
    "MergeIncidentsRequest",
    "RejectIncidentRequest",
    "TriageError",
    "TriageIncidentQueue",
    "TriageInputInvalid",
    "TriageQueueItem",
    "TriageService",
    "TriageStateConflict",
    "VerifyIncidentRequest",
    "create_triage_router",
    "parse_merge",
    "parse_rejection_reason",
    "parse_severity",
    "triage_authority",
]
