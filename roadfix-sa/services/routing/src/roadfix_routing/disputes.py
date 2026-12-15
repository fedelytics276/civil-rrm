"""Ownership disputes (Requirements 6.6, 6.7, 6.8, 6.9).

:class:`DisputeService` holds the logic; :mod:`roadfix_routing.tasks` (Celery) and
:mod:`roadfix_routing.api` (FastAPI) only call it.

**Raising a dispute (6.6, 6.7).** A Triage_Officer of the Authority currently assigned to an
open Incident (``incident:ownership:dispute``, own Authority) proposes another owning
Authority with a reason of 1 to 500 characters. :func:`dispute_violations` lists every
failing condition: no proposed Authority, the proposed Authority is the current one or is not
registered, no reason, a reason over 500 characters, or an unresolved dispute already open on
the Incident. Any violation rejects the dispute with :class:`DisputeRejected` and nothing is
written. Otherwise an ``ownership_dispute`` row (status ``open``, ``created_at``) and its
War_Room notification are written with one Audit_Log entry; the Incident keeps its Authority.

**War_Room notification within 15 minutes (6.6).** Notifications go through a durable outbox
(``ownership_dispute_notification``) written in the same transaction as the dispute change.
After commit the service hands the new rows to the pluggable :class:`DisputeNotifier`; the
``deliver_dispute_notifications`` Beat sweep (:mod:`roadfix_routing.tasks`, every 60 s)
delivers any row still pending, so the 15-minute target holds if the process stops after
commit or the notifier fails. Delivery is at least once: a notifier should ignore a repeated
:attr:`DisputeNotification.notification_id`. Until the Notification_Service (task 14.3)
provides a notifier, :class:`InMemoryDisputeNotifier` is the default, and open disputes are
also listed in the War_Room dispute queue (:meth:`DisputeService.open_disputes`).

**Resolving (6.8, 6.9).** A War_Room_Operator (``incident:ownership:resolve``) resolves an
open dispute:

* ``reassigned`` in favour of another registered, non-routing-blocked Authority (the proposed
  one unless another is named): the Incident becomes ``assigned`` to it with a new
  ``assigned_at`` (the acknowledgement SLA restarts; the repair SLA keeps ``verified_at``,
  8.7), its configuration snapshot is retaken for the new Authority, and an
  ``incident_assignment`` row of method ``ownership dispute`` names the previous Authority.
  The owner of the Incident's matched Road_Segment is updated in the Road_Ownership_Map under
  the single-owner invariant (:mod:`roadfix_geo_io.ownership`, 6.1). The reassignment, the
  Road_Ownership_Map change and the dispute resolution are separate Audit_Log entries. The
  previous and the new Authority are notified, and an
  :class:`~roadfix_common.events.IncidentStatusChanged` (cause ``ownership dispute
  reassignment``) is published after commit.
* ``confirmed``: the Incident and the Road_Ownership_Map are unchanged, the dispute is closed
  with one Audit_Log entry and the disputing Authority is notified.

**For the Escalation_Service (task 7.3, 6.10).** An unresolved dispute has status ``open``;
its 5 working days run from ``ownership_dispute.created_at``
(``ix_ownership_dispute_open_created_at`` indexes the open ones).

Lock order is Incident, then dispute, as in the Routing_Engine, so concurrent disputes on one
Incident serialise and the second sees the first (6.7).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from pydantic import Field
from sqlalchemy import Connection, Row, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditedTransaction, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.config import routing_status, snapshot_incident
from roadfix_common.domain import (
    AssignmentMethod,
    DisputeNotificationRecipient,
    DomainModel,
    IncidentStatus,
    OwnershipDisputeResolution,
    OwnershipDisputeStatus,
    Severity,
)
from roadfix_common.events import (
    IncidentStatusChanged,
    InMemoryStatusChangeBus,
    StatusChangeCause,
    StatusChangePublisher,
)
from roadfix_geo_io.importer import ROAD_SEGMENT_RECORD_TYPE
from roadfix_geo_io.ownership import OwnershipChangeRejected, check_single_owner, verify_stored_owners
from roadfix_routing.service import INCIDENT_RECORD_TYPE, IncidentNotFound

logger = logging.getLogger(__name__)

DISPUTE_RECORD_TYPE = "ownership_dispute"
DISPUTE_QUEUE_RECORD_TYPE = "ownership_dispute_queue"
REASON_MAX_LENGTH = 500
"""Requirement 6.6: the dispute reason is 1 to 500 characters."""
WAR_ROOM_NOTIFICATION_DEADLINE = timedelta(minutes=15)
"""Requirement 6.6: the War_Room is notified within 15 minutes of dispute creation."""
DEFAULT_BATCH_SIZE = 200
_LAST_ERROR_MAX = 1000

Recipient = DisputeNotificationRecipient


# --- Requests, results and errors ---------------------------------------------------------------


class OwnershipDisputeRequest(DomainModel):
    """A Triage_Officer's dispute of an Incident's owning Authority (Requirement 6.6).

    Both fields are optional here so that :func:`dispute_violations` can name each missing one
    (6.7); surrounding whitespace is removed.
    """

    proposed_authority_id: str | None = Field(default=None, max_length=100)
    reason: str | None = None


class DisputeResolutionRequest(DomainModel):
    """A War_Room_Operator's resolution (Requirements 6.8, 6.9).

    For ``reassigned``, ``authority_id`` is the Authority the Incident moves to; it defaults to
    the proposed Authority. For ``confirmed`` it may be omitted or must name the current one.
    """

    resolution: OwnershipDisputeResolution
    authority_id: str | None = Field(default=None, max_length=100)


class DisputeViolationCode(StrEnum):
    MISSING_PROPOSED_AUTHORITY = "missing_proposed_authority"
    PROPOSED_IS_CURRENT = "proposed_is_current"
    UNKNOWN_AUTHORITY = "unknown_authority"
    MISSING_REASON = "missing_reason"
    REASON_TOO_LONG = "reason_too_long"
    DISPUTE_ALREADY_OPEN = "dispute_already_open"
    AUTHORITY_ROUTING_BLOCKED = "authority_routing_blocked"
    CONFIRMED_AUTHORITY_NOT_CURRENT = "confirmed_authority_not_current"


class DisputeViolation(DomainModel):
    field: str
    code: DisputeViolationCode
    message: str


class OwnershipDispute(DomainModel):
    id: UUID
    incident_id: UUID
    disputing_authority_id: str
    disputed_by: str
    proposed_authority_id: str
    reason: str
    road_segment_id: str | None
    status: OwnershipDisputeStatus
    created_at: datetime
    resolution: OwnershipDisputeResolution | None = None
    resolved_authority_id: str | None = None
    resolved_at: datetime | None = None
    resolved_by: str | None = None


class DisputeQueueItem(DomainModel):
    dispute: OwnershipDispute
    incident_status: IncidentStatus
    severity: Severity | None
    longitude: float
    latitude: float
    war_room_notified_at: datetime | None
    """When the War_Room notification was delivered, or ``None`` while pending."""


class DisputeQueue(DomainModel):
    """Open ownership disputes for the War_Room, oldest first."""

    open_count: int
    items: tuple[DisputeQueueItem, ...]


class DisputeResolutionResult(DomainModel):
    dispute: OwnershipDispute
    incident_authority_id: str
    road_ownership_map_updated: bool
    """``True`` if the matched Road_Segment's owner changed (6.8)."""


class DisputeError(Exception):
    """Base of the ownership dispute refusals."""


class DisputeRejected(DisputeError, ValueError):
    """The dispute or resolution failed validation; nothing was changed (Requirement 6.7)."""

    def __init__(self, violations: Sequence[DisputeViolation]) -> None:
        if not violations:
            raise ValueError("a rejected dispute needs at least one violation")
        self.violations = tuple(violations)
        super().__init__("; ".join(v.message for v in self.violations))


class OwnershipDisputeNotFound(DisputeError, LookupError):
    def __init__(self, dispute_id: UUID) -> None:
        super().__init__(f"Ownership dispute {dispute_id} does not exist")


class IncidentNotDisputable(DisputeError):
    """The Incident is not an open Incident assigned to the dispute's Authority."""

    def __init__(self, incident_id: UUID, detail: str) -> None:
        super().__init__(f"Incident {incident_id} {detail}")


class DisputeAlreadyResolved(DisputeError):
    def __init__(self, dispute_id: UUID) -> None:
        super().__init__(f"Ownership dispute {dispute_id} is already resolved")


def dispute_violations(
    request: OwnershipDisputeRequest,
    *,
    current_authority_id: str,
    registered_authorities: Collection[str],
    has_open_dispute: bool,
) -> list[DisputeViolation]:
    """Every failing condition of a new dispute on an Incident (Requirement 6.7), in field order."""
    violations: list[DisputeViolation] = []
    proposed = request.proposed_authority_id or None
    if proposed is None:
        violations.append(
            DisputeViolation(
                field="proposed_authority_id",
                code=DisputeViolationCode.MISSING_PROPOSED_AUTHORITY,
                message="A proposed owning Authority is required",
            )
        )
    elif proposed == current_authority_id:
        violations.append(
            DisputeViolation(
                field="proposed_authority_id",
                code=DisputeViolationCode.PROPOSED_IS_CURRENT,
                message=f"The proposed owning Authority must differ from the assigned Authority {proposed}",
            )
        )
    elif proposed not in registered_authorities:
        violations.append(
            DisputeViolation(
                field="proposed_authority_id",
                code=DisputeViolationCode.UNKNOWN_AUTHORITY,
                message=f"Authority {proposed} does not exist",
            )
        )
    reason = request.reason or ""
    if not reason:
        violations.append(
            DisputeViolation(
                field="reason", code=DisputeViolationCode.MISSING_REASON, message="A reason for the dispute is required"
            )
        )
    elif len(reason) > REASON_MAX_LENGTH:
        violations.append(
            DisputeViolation(
                field="reason",
                code=DisputeViolationCode.REASON_TOO_LONG,
                message=f"The reason must be at most {REASON_MAX_LENGTH} characters (got {len(reason)})",
            )
        )
    if has_open_dispute:
        violations.append(
            DisputeViolation(
                field="incident_id",
                code=DisputeViolationCode.DISPUTE_ALREADY_OPEN,
                message="The Incident already has an unresolved ownership dispute",
            )
        )
    return violations


# --- Notifications ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DisputeNotification:
    """One notification owed for an ownership dispute, as stored in the outbox."""

    notification_id: int
    dispute_id: UUID
    incident_id: UUID
    recipient: DisputeNotificationRecipient
    authority_id: str | None
    """The Authority to notify; ``None`` for the War_Room."""
    created_at: datetime
    dispute_status: OwnershipDisputeStatus
    resolution: OwnershipDisputeResolution | None
    disputing_authority_id: str
    proposed_authority_id: str
    resolved_authority_id: str | None
    reason: str
    dispute_created_at: datetime


@runtime_checkable
class DisputeNotifier(Protocol):
    """Delivers dispute notifications (the Notification_Service once task 14.3 provides it).

    Raise to leave the notification pending; the delivery sweep retries it.
    """

    def notify(self, notification: DisputeNotification) -> None: ...


class InMemoryDisputeNotifier:
    """Keeps delivered notifications in :attr:`notifications`; the default and the test double."""

    def __init__(self) -> None:
        self.notifications: list[DisputeNotification] = []

    def notify(self, notification: DisputeNotification) -> None:
        self.notifications.append(notification)


@dataclass(frozen=True, slots=True)
class NotificationSweepResult:
    delivered: int = 0
    failed: int = 0
    overdue_war_room: int = 0
    """War_Room notifications still pending 15 minutes after their dispute was created."""


# --- SQL ----------------------------------------------------------------------------------------

_OPEN = OwnershipDisputeStatus.OPEN.value
_DISPUTE_COLUMNS = (
    "d.id, d.incident_id, d.disputing_authority_id, d.disputed_by, d.proposed_authority_id, d.reason,"
    " d.road_segment_id, d.status, d.created_at, d.resolution, d.resolved_authority_id, d.resolved_at, d.resolved_by"
)
_LOCK_INCIDENT = text(
    "SELECT id, status, severity, authority_id, road_segment_id FROM incident WHERE id = :id FOR UPDATE"
)
_HAS_OPEN_DISPUTE = text(
    f"SELECT EXISTS (SELECT 1 FROM ownership_dispute WHERE incident_id = :id AND status = '{_OPEN}')"
)
_REGISTERED = text("SELECT id FROM authority WHERE id = ANY(CAST(:ids AS text[]))")
_INSERT_DISPUTE = text(
    f"""
    INSERT INTO ownership_dispute AS d
        (incident_id, disputing_authority_id, disputed_by, proposed_authority_id, reason, road_segment_id,
         status, created_at)
    VALUES (:incident_id, :disputing, :disputed_by, :proposed, :reason, :road_segment_id, '{_OPEN}', :now)
    RETURNING {_DISPUTE_COLUMNS}
    """
)
_DISPUTE_INCIDENT = text("SELECT incident_id FROM ownership_dispute WHERE id = :id")
_LOCK_DISPUTE = text(f"SELECT {_DISPUTE_COLUMNS} FROM ownership_dispute d WHERE d.id = :id FOR UPDATE")
_RESOLVE_DISPUTE = text(
    f"""
    UPDATE ownership_dispute AS d SET
        status = '{OwnershipDisputeStatus.RESOLVED.value}',
        resolution = :resolution,
        resolved_authority_id = :authority_id,
        resolved_at = :now,
        resolved_by = :actor
    WHERE d.id = :id
    RETURNING {_DISPUTE_COLUMNS}
    """
)
_INSERT_NOTIFICATION = text(
    """
    INSERT INTO ownership_dispute_notification (dispute_id, recipient, authority_id, created_at)
    VALUES (:dispute_id, :recipient, :authority_id, :now)
    RETURNING id
    """
)
_REASSIGN = text(
    f"""
    UPDATE incident SET
        status = '{IncidentStatus.ASSIGNED.value}',
        authority_id = :authority_id,
        assigned_at = :now,
        config_snapshot = NULL,
        updated_at = :now
    WHERE id = :id
    """
)
_INSERT_ASSIGNMENT = text(
    f"""
    INSERT INTO incident_assignment
        (incident_id, authority_id, previous_authority_id, method, road_segment_id, distance_m, assigned_at, assigned_by)
    VALUES (:incident_id, :authority_id, :previous_authority_id, '{AssignmentMethod.OWNERSHIP_DISPUTE.value}',
            :road_segment_id, NULL, :now, :actor)
    """
)
_LOCK_SEGMENT_OWNER = text("SELECT owner_authority_id FROM road_segment WHERE id = :id FOR UPDATE")
_SET_SEGMENT_OWNER = text("UPDATE road_segment SET owner_authority_id = :owner, updated_at = :now WHERE id = :id")
_OPEN_COUNT = text(f"SELECT count(*) FROM ownership_dispute WHERE status = '{_OPEN}'")
_QUEUE = text(
    f"""
    SELECT {_DISPUTE_COLUMNS}, i.status AS incident_status, i.severity,
           ST_X(i.location) AS longitude, ST_Y(i.location) AS latitude,
           (SELECT min(n.delivered_at) FROM ownership_dispute_notification n
            WHERE n.dispute_id = d.id AND n.recipient = '{Recipient.WAR_ROOM.value}') AS war_room_notified_at
    FROM ownership_dispute d JOIN incident i ON i.id = d.incident_id
    WHERE d.status = '{_OPEN}'
    ORDER BY d.created_at, d.id
    LIMIT :limit OFFSET :offset
    """
)
_LOCK_PENDING_NOTIFICATIONS = text(
    """
    SELECT n.id, n.dispute_id, n.recipient, n.authority_id, n.created_at,
           d.incident_id, d.status, d.resolution, d.disputing_authority_id, d.proposed_authority_id,
           d.resolved_authority_id, d.reason, d.created_at AS dispute_created_at
    FROM ownership_dispute_notification n JOIN ownership_dispute d ON d.id = n.dispute_id
    WHERE n.delivered_at IS NULL
      AND (:all OR n.id = ANY(CAST(:ids AS bigint[])))
      AND NOT (n.id = ANY(CAST(:seen AS bigint[])))
    ORDER BY n.created_at, n.id
    LIMIT :limit
    FOR UPDATE OF n SKIP LOCKED
    """
)
_MARK_DELIVERED = text(
    "UPDATE ownership_dispute_notification SET delivered_at = :now, attempts = attempts + 1, last_error = NULL"
    " WHERE id = :id"
)
_MARK_FAILED = text(
    "UPDATE ownership_dispute_notification SET attempts = attempts + 1, last_error = :error WHERE id = :id"
)
_OVERDUE_WAR_ROOM = text(
    f"""
    SELECT count(*) FROM ownership_dispute_notification n JOIN ownership_dispute d ON d.id = n.dispute_id
    WHERE n.delivered_at IS NULL AND n.recipient = '{Recipient.WAR_ROOM.value}' AND d.created_at <= :cutoff
    """
)


def _dispute(row: Row[Any]) -> OwnershipDispute:
    return OwnershipDispute(
        id=row.id,
        incident_id=row.incident_id,
        disputing_authority_id=row.disputing_authority_id,
        disputed_by=row.disputed_by,
        proposed_authority_id=row.proposed_authority_id,
        reason=row.reason,
        road_segment_id=row.road_segment_id,
        status=OwnershipDisputeStatus(row.status),
        created_at=row.created_at,
        resolution=None if row.resolution is None else OwnershipDisputeResolution(row.resolution),
        resolved_authority_id=row.resolved_authority_id,
        resolved_at=row.resolved_at,
        resolved_by=row.resolved_by,
    )


def _severity(value: str | None) -> Severity | None:
    return None if value is None else Severity(value)


def _registered(connection: Connection, ids: Sequence[str]) -> set[str]:
    return set(connection.execute(_REGISTERED, {"ids": list(ids)}).scalars())


# --- Service ------------------------------------------------------------------------------------


class DisputeService:
    """Raises, lists and resolves ownership disputes and delivers their notifications."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        notifier: DisputeNotifier | None = None,
        publisher: StatusChangePublisher | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._factory = factory
        self._access = access
        self.notifier: DisputeNotifier = notifier if notifier is not None else InMemoryDisputeNotifier()
        self.publisher: StatusChangePublisher = publisher if publisher is not None else InMemoryStatusChangeBus()
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    # --- Raising a dispute (6.6, 6.7) -------------------------------------------------------

    def create_dispute(
        self, principal: Principal, incident_id: UUID, request: OwnershipDisputeRequest
    ) -> OwnershipDispute:
        """Record a dispute of the Incident's owning Authority and queue the War_Room notification.

        Raises ``AccessDenied`` (not a Triage_Officer of the assigned Authority),
        :class:`~roadfix_routing.service.IncidentNotFound`, :class:`IncidentNotDisputable`
        (no Authority, or not open), :class:`DisputeRejected` (6.7) or ``AuditWriteError``.
        """
        permission = Permission.INCIDENT_OWNERSHIP_DISPUTE
        self._access.require(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id)))
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            incident = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
            if incident is None:
                raise IncidentNotFound(incident_id)
            scope = ResourceScope(authority_id=incident.authority_id)
            self._access.authorize(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id), scope))
            if incident.authority_id is None or not IncidentStatus(incident.status).is_open:
                raise IncidentNotDisputable(incident_id, "is not an open Incident assigned to an Authority")
            proposed = request.proposed_authority_id
            violations = dispute_violations(
                request,
                current_authority_id=incident.authority_id,
                registered_authorities=_registered(connection, [proposed] if proposed else []),
                has_open_dispute=connection.execute(_HAS_OPEN_DISPUTE, {"id": incident_id}).scalar_one(),
            )
            if violations:
                raise DisputeRejected(violations)
            now = self.audit.clock.now()
            dispute = _dispute(
                connection.execute(
                    _INSERT_DISPUTE,
                    {
                        "incident_id": incident_id,
                        "disputing": incident.authority_id,
                        "disputed_by": principal.subject,
                        "proposed": proposed,
                        "reason": request.reason,
                        "road_segment_id": incident.road_segment_id,
                        "now": now,
                    },
                ).one()
            )
            notification_ids = self._queue_notifications(connection, dispute.id, [(Recipient.WAR_ROOM, None)], now)
            tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CREATE,
                    record_type=DISPUTE_RECORD_TYPE,
                    record_id=str(dispute.id),
                    new_value={
                        "incident_id": incident_id,
                        "disputing_authority_id": dispute.disputing_authority_id,
                        "disputed_by": dispute.disputed_by,
                        "proposed_authority_id": dispute.proposed_authority_id,
                        "reason": dispute.reason,
                        "road_segment_id": dispute.road_segment_id,
                        "status": dispute.status,
                        "created_at": dispute.created_at,
                        "notify": [Recipient.WAR_ROOM],
                    },
                )
            )
        self._deliver_after_commit(notification_ids)
        return dispute

    # --- War_Room queue ---------------------------------------------------------------------

    def open_disputes(self, principal: Principal, *, limit: int = 100, offset: int = 0) -> DisputeQueue:
        """Open ownership disputes, oldest first, for War_Room_Operators."""
        self._access.require(
            principal, Permission.INCIDENT_OWNERSHIP_RESOLVE, ResourceRef(DISPUTE_QUEUE_RECORD_TYPE, _OPEN)
        )
        with self._factory() as session, session.begin():
            connection = session.connection()
            total = connection.execute(_OPEN_COUNT).scalar_one()
            rows = connection.execute(_QUEUE, {"limit": limit, "offset": offset}).all()
        items = tuple(
            DisputeQueueItem(
                dispute=_dispute(r),
                incident_status=IncidentStatus(r.incident_status),
                severity=_severity(r.severity),
                longitude=r.longitude,
                latitude=r.latitude,
                war_room_notified_at=r.war_room_notified_at,
            )
            for r in rows
        )
        return DisputeQueue(open_count=total, items=items)

    # --- Resolving (6.8, 6.9) ---------------------------------------------------------------

    def resolve_dispute(
        self, principal: Principal, dispute_id: UUID, request: DisputeResolutionRequest
    ) -> DisputeResolutionResult:
        """Resolve an open dispute by reassigning the Incident (6.8) or confirming its Authority (6.9).

        Raises ``AccessDenied``, :class:`OwnershipDisputeNotFound`, :class:`DisputeAlreadyResolved`,
        :class:`IncidentNotDisputable` (the Incident was closed or reassigned meanwhile),
        :class:`DisputeRejected` (unusable Authority), ``OwnershipChangeRejected`` (6.1) or
        ``AuditWriteError``. Nothing is changed when any of these is raised.
        """
        permission = Permission.INCIDENT_OWNERSHIP_RESOLVE
        self._access.require(principal, permission, ResourceRef(DISPUTE_RECORD_TYPE, str(dispute_id)))
        event: IncidentStatusChanged | None = None
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            incident_id = connection.execute(_DISPUTE_INCIDENT, {"id": dispute_id}).scalar_one_or_none()
            if incident_id is None:
                raise OwnershipDisputeNotFound(dispute_id)
            incident = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one()
            dispute = _dispute(connection.execute(_LOCK_DISPUTE, {"id": dispute_id}).one())
            scope = ResourceScope(authority_id=dispute.disputing_authority_id)
            self._access.authorize(principal, permission, ResourceRef(DISPUTE_RECORD_TYPE, str(dispute_id), scope))
            if dispute.status is not OwnershipDisputeStatus.OPEN:
                raise DisputeAlreadyResolved(dispute_id)
            if incident.authority_id != dispute.disputing_authority_id or not IncidentStatus(incident.status).is_open:
                raise IncidentNotDisputable(
                    incident_id, f"is no longer an open Incident assigned to {dispute.disputing_authority_id}"
                )
            now = self.audit.clock.now()
            if request.resolution is OwnershipDisputeResolution.CONFIRMED:
                resolved, map_updated, notification_ids = self._confirm(tx, principal, dispute, request, now)
            else:
                resolved, map_updated, notification_ids, event = self._reassign(
                    tx, principal, dispute, incident, request, now
                )
        if event is not None:
            self._publish(event)
        self._deliver_after_commit(notification_ids)
        assert resolved.resolved_authority_id is not None
        return DisputeResolutionResult(
            dispute=resolved, incident_authority_id=resolved.resolved_authority_id, road_ownership_map_updated=map_updated
        )

    def _confirm(
        self,
        tx: AuditedTransaction,
        principal: Principal,
        dispute: OwnershipDispute,
        request: DisputeResolutionRequest,
        now: datetime,
    ) -> tuple[OwnershipDispute, bool, list[int]]:
        current = dispute.disputing_authority_id
        if request.authority_id not in (None, current):
            raise DisputeRejected(
                [
                    DisputeViolation(
                        field="authority_id",
                        code=DisputeViolationCode.CONFIRMED_AUTHORITY_NOT_CURRENT,
                        message=f"Confirming keeps the assigned Authority {current}; use reassigned to move the Incident",
                    )
                ]
            )
        connection = tx.session.connection()
        resolved = self._close(connection, dispute, OwnershipDisputeResolution.CONFIRMED, current, principal, now)
        notification_ids = self._queue_notifications(
            connection, dispute.id, [(Recipient.DISPUTING_AUTHORITY, current)], now
        )
        tx.record(self._resolution_record(principal, dispute, resolved, [Recipient.DISPUTING_AUTHORITY], False))
        return resolved, False, notification_ids

    def _reassign(
        self,
        tx: AuditedTransaction,
        principal: Principal,
        dispute: OwnershipDispute,
        incident: Row[Any],
        request: DisputeResolutionRequest,
        now: datetime,
    ) -> tuple[OwnershipDispute, bool, list[int], IncidentStatusChanged]:
        connection = tx.session.connection()
        previous = dispute.disputing_authority_id
        target = request.authority_id or dispute.proposed_authority_id
        self._check_reassignable(connection, target, previous)

        # 1. Incident reassignment (8.7: acknowledgement SLA restarts, repair SLA keeps verified_at).
        connection.execute(_REASSIGN, {"id": incident.id, "authority_id": target, "now": now})
        connection.execute(
            _INSERT_ASSIGNMENT,
            {
                "incident_id": incident.id,
                "authority_id": target,
                "previous_authority_id": previous,
                "road_segment_id": incident.road_segment_id,
                "now": now,
                "actor": principal.subject,
            },
        )
        snapshot = snapshot_incident(connection, incident.id, onboarded_at=now)
        incident_entry = tx.record(
            AuditRecord(
                actor=principal.subject,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(incident.id),
                previous_value={"status": incident.status, "authority_id": previous},
                new_value={
                    "status": IncidentStatus.ASSIGNED,
                    "authority_id": target,
                    "assigned_at": now,
                    "road_segment_id": incident.road_segment_id,
                    "routing": StatusChangeCause.OWNERSHIP_DISPUTE_REASSIGNED,
                    "method": AssignmentMethod.OWNERSHIP_DISPUTE,
                    "ownership_dispute_id": dispute.id,
                    "config_version": None if snapshot is None else snapshot.version,
                },
            )
        )

        # 2. Road_Ownership_Map change of the matched Road_Segment, as its own entry (6.8, 6.1).
        map_updated = False
        segment_id = incident.road_segment_id
        if segment_id is not None:
            owner_before = self._set_segment_owner(connection, segment_id, target, now)
            if owner_before is not None:
                map_updated = True
                tx.record(
                    AuditRecord(
                        actor=principal.subject,
                        action_type=AuditActionType.CHANGE,
                        record_type=ROAD_SEGMENT_RECORD_TYPE,
                        record_id=segment_id,
                        previous_value={"owner_authority_id": owner_before},
                        new_value={
                            "owner_authority_id": target,
                            "changed_fields": ["owner_authority_id"],
                            "ownership_dispute_id": dispute.id,
                            "incident_id": incident.id,
                        },
                    )
                )

        # 3. The dispute resolution and the notifications to both Authorities.
        resolved = self._close(connection, dispute, OwnershipDisputeResolution.REASSIGNED, target, principal, now)
        recipients = [(Recipient.PREVIOUS_AUTHORITY, previous), (Recipient.NEW_AUTHORITY, target)]
        notification_ids = self._queue_notifications(connection, dispute.id, recipients, now)
        tx.record(self._resolution_record(principal, dispute, resolved, [r for r, _ in recipients], map_updated))
        event = IncidentStatusChanged(
            incident_id=incident.id,
            previous_status=IncidentStatus(incident.status),
            new_status=IncidentStatus.ASSIGNED,
            changed_at=incident_entry.occurred_at,
            actor=principal.subject,
            cause=StatusChangeCause.OWNERSHIP_DISPUTE_REASSIGNED,
            audit_entry_id=incident_entry.id,
            authority_id=target,
            severity=_severity(incident.severity),
        )
        return resolved, map_updated, notification_ids, event

    @staticmethod
    def _check_reassignable(connection: Connection, target: str, current: str) -> None:
        field = "authority_id"
        if target == current:
            violation = DisputeViolation(
                field=field,
                code=DisputeViolationCode.PROPOSED_IS_CURRENT,
                message=f"Reassignment needs an Authority other than the assigned Authority {current}",
            )
        elif not _registered(connection, [target]):
            violation = DisputeViolation(
                field=field, code=DisputeViolationCode.UNKNOWN_AUTHORITY, message=f"Authority {target} does not exist"
            )
        elif (status := routing_status(connection, target)).blocked:
            labels = " and ".join(m.label for m in status.missing)
            violation = DisputeViolation(
                field=field,
                code=DisputeViolationCode.AUTHORITY_ROUTING_BLOCKED,
                message=f"Assignment to {target} is blocked until it configures the {labels}",
            )
        else:
            return
        raise DisputeRejected([violation])

    @staticmethod
    def _set_segment_owner(connection: Connection, segment_id: str, owner: str, now: datetime) -> str | None:
        """Make ``owner`` the single owner of the Road_Segment; returns the previous owner, or
        ``None`` if it already owned it. Raises ``OwnershipChangeRejected`` (Requirement 6.1)."""
        before = connection.execute(_LOCK_SEGMENT_OWNER, {"id": segment_id}).scalar_one_or_none()
        if before == owner:
            return None
        violations = check_single_owner([(segment_id, owner)], _registered(connection, [owner]))
        if violations:
            raise OwnershipChangeRejected(violations)
        connection.execute(_SET_SEGMENT_OWNER, {"id": segment_id, "owner": owner, "now": now})
        violations = verify_stored_owners(connection, {segment_id: owner})
        if violations:
            raise OwnershipChangeRejected(violations)
        return before

    @staticmethod
    def _close(
        connection: Connection,
        dispute: OwnershipDispute,
        resolution: OwnershipDisputeResolution,
        authority_id: str,
        principal: Principal,
        now: datetime,
    ) -> OwnershipDispute:
        row = connection.execute(
            _RESOLVE_DISPUTE,
            {
                "id": dispute.id,
                "resolution": resolution.value,
                "authority_id": authority_id,
                "now": now,
                "actor": principal.subject,
            },
        ).one()
        return _dispute(row)

    @staticmethod
    def _resolution_record(
        principal: Principal,
        dispute: OwnershipDispute,
        resolved: OwnershipDispute,
        notify: list[DisputeNotificationRecipient],
        map_updated: bool,
    ) -> AuditRecord:
        return AuditRecord(
            actor=principal.subject,
            action_type=AuditActionType.CHANGE,
            record_type=DISPUTE_RECORD_TYPE,
            record_id=str(dispute.id),
            previous_value={"status": dispute.status},
            new_value={
                "status": resolved.status,
                "resolution": resolved.resolution,
                "resolved_authority_id": resolved.resolved_authority_id,
                "resolved_at": resolved.resolved_at,
                "incident_id": dispute.incident_id,
                "road_ownership_map_updated": map_updated,
                "notify": notify,
            },
        )

    # --- Notification delivery --------------------------------------------------------------

    @staticmethod
    def _queue_notifications(
        connection: Connection,
        dispute_id: UUID,
        recipients: Sequence[tuple[DisputeNotificationRecipient, str | None]],
        now: datetime,
    ) -> list[int]:
        return [
            connection.execute(
                _INSERT_NOTIFICATION,
                {"dispute_id": dispute_id, "recipient": recipient.value, "authority_id": authority_id, "now": now},
            ).scalar_one()
            for recipient, authority_id in recipients
        ]

    def deliver_notifications(self, ids: Sequence[int] | None = None) -> NotificationSweepResult:
        """Hand pending notifications to the notifier (all pending ones, or only ``ids``).

        A notification the notifier accepts is marked delivered; one it refuses stays pending
        with the error, for the next sweep. Each notification is tried once per call.
        """
        delivered = failed = 0
        seen: list[int] = []
        while True:
            with self._factory() as session, session.begin():
                connection = session.connection()
                rows = connection.execute(
                    _LOCK_PENDING_NOTIFICATIONS,
                    {"all": ids is None, "ids": list(ids or []), "seen": seen, "limit": self._batch_size},
                ).all()
                for row in rows:
                    seen.append(row.id)
                    try:
                        self.notifier.notify(self._notification(row))
                    except Exception as exc:
                        logger.warning("dispute notification %s not delivered", row.id, exc_info=True)
                        error = f"{type(exc).__name__}: {exc}"[:_LAST_ERROR_MAX]
                        connection.execute(_MARK_FAILED, {"id": row.id, "error": error})
                        failed += 1
                        continue
                    connection.execute(_MARK_DELIVERED, {"id": row.id, "now": self.audit.clock.now()})
                    delivered += 1
                cutoff = self.audit.clock.now() - WAR_ROOM_NOTIFICATION_DEADLINE
                overdue = connection.execute(_OVERDUE_WAR_ROOM, {"cutoff": cutoff}).scalar_one()
            if len(rows) < self._batch_size:
                break
        if overdue:
            logger.warning("%d War_Room dispute notification(s) pending past the 15-minute target", overdue)
        return NotificationSweepResult(delivered=delivered, failed=failed, overdue_war_room=overdue)

    @staticmethod
    def _notification(row: Row[Any]) -> DisputeNotification:
        return DisputeNotification(
            notification_id=row.id,
            dispute_id=row.dispute_id,
            incident_id=row.incident_id,
            recipient=DisputeNotificationRecipient(row.recipient),
            authority_id=row.authority_id,
            created_at=row.created_at,
            dispute_status=OwnershipDisputeStatus(row.status),
            resolution=None if row.resolution is None else OwnershipDisputeResolution(row.resolution),
            disputing_authority_id=row.disputing_authority_id,
            proposed_authority_id=row.proposed_authority_id,
            resolved_authority_id=row.resolved_authority_id,
            reason=row.reason,
            dispute_created_at=row.dispute_created_at,
        )

    def _deliver_after_commit(self, ids: Sequence[int]) -> None:
        """Deliver right after commit; on any failure the sweep delivers within the target."""
        if not ids:
            return
        try:
            self.deliver_notifications(ids)
        except Exception:
            logger.exception("could not deliver dispute notifications %s; the sweep will", list(ids))

    def _publish(self, event: IncidentStatusChanged) -> None:
        try:
            self.publisher.publish(event)
        except Exception:
            logger.exception("could not publish status change %s of Incident %s", event.event_id, event.incident_id)


__all__ = [
    "DEFAULT_BATCH_SIZE",
    "DISPUTE_QUEUE_RECORD_TYPE",
    "DISPUTE_RECORD_TYPE",
    "REASON_MAX_LENGTH",
    "WAR_ROOM_NOTIFICATION_DEADLINE",
    "DisputeAlreadyResolved",
    "DisputeError",
    "DisputeNotification",
    "DisputeNotifier",
    "DisputeQueue",
    "DisputeQueueItem",
    "DisputeRejected",
    "DisputeResolutionRequest",
    "DisputeResolutionResult",
    "DisputeService",
    "DisputeViolation",
    "DisputeViolationCode",
    "IncidentNotDisputable",
    "InMemoryDisputeNotifier",
    "NotificationSweepResult",
    "OwnershipDispute",
    "OwnershipDisputeNotFound",
    "OwnershipDisputeRequest",
    "dispute_violations",
]
