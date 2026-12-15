"""Escalation_Service: acknowledgement escalation, SLA_Breach and dispute escalation
(Requirements 6.10, 8.1-8.5, 8.7).

:class:`EscalationService` holds the logic; :mod:`roadfix_escalation.tasks` (Celery Beat) and
:mod:`roadfix_escalation.api` (FastAPI) only call it. "Now" comes from the Audit_Log clock
(an injectable :class:`~roadfix_common.clock.Clock`), so every timer can be driven by a
:class:`~roadfix_common.clock.ManualClock`. Deadlines are in :mod:`roadfix_escalation.timeline`.

**Assignments.** An assignment is an Incident's Authority plus ``incident.assigned_at``. The
acknowledgement SLA runs from ``assigned_at`` using ``acknowledgement_sla_hours`` of the
Incident's configuration snapshot (18.5), which the Routing_Engine and the dispute
reassignment take for the assigned Authority.

**Acknowledgement (8.2).** :meth:`EscalationService.acknowledge` lets a Triage_Officer or
Roads_Manager of the assigned Authority (``incident:acknowledge``, own Authority) acknowledge an
``assigned`` or ``scheduled`` Incident. It writes one ``incident_acknowledgement`` row for the
current assignment and one Audit_Log entry; acknowledging again returns the stored row.

**Three-tier escalation (8.2-8.4).** :meth:`EscalationService.escalate_unacknowledged` (Beat,
every 60 s) finds ``assigned`` Incidents whose current assignment has no acknowledgement and
whose next tier is due (tier ``n`` at ``assigned_at`` + ``n`` acknowledgement SLA periods). For
each due tier, lowest first, it writes an ``incident_escalation`` row (the mark on the Incident),
an outbox notification and an Audit_Log entry: level 1 notifies the Authority Roads_Manager,
level 2 the Authority head of department, level 3 places the Incident in the War_Room
escalation queue (:meth:`EscalationService.war_room_queue`) and notifies the War_Room. An
Incident that has moved on to ``scheduled`` or later has been acted on by its Authority and is
no longer escalated. The Notification_Service (task 14.3) resolves the people behind each
recipient.

**Reassignment (8.7).** A reassignment (ownership dispute, 6.8) sets a new Authority and
``assigned_at`` and re-snapshots the configuration, so the new assignment has no
acknowledgement and no tier: the acknowledgement SLA restarts with the new Authority's value,
the earlier assignment's tiers no longer apply and the Incident leaves the War_Room escalation
queue. :meth:`EscalationService.cancel_superseded` cancels the earlier assignment's notifications
still pending (one Audit_Log entry per Incident); delivery also never sends them. It runs on the
``ownership dispute reassignment`` status change and before each escalation sweep. The repair
SLA keeps running from ``verified_at``.

**SLA_Breach (8.5).** :meth:`EscalationService.mark_sla_breaches` (Beat, every 60 s) marks each
``verified``, ``assigned`` or ``scheduled`` Incident whose repair SLA (snapshot value, else the
Platform default; 8.1) has expired since ``verified_at``: ``sla_breach_marked_at`` and the missed
deadline ``sla_breach_repair_due_at``, with an Audit_Log entry. The mark is never cleared, so it
stays after repair. An Incident repaired at or after its deadline before a sweep marked it is
marked by :meth:`EscalationService.record_repair`, called on the ``repaired`` status change.

**Dispute escalation (6.10).** :meth:`EscalationService.escalate_disputes` (Beat, every 60 s)
escalates each ``open`` ownership dispute 5 working days after ``created_at`` to the War_Room
head: ``ownership_dispute.escalated_at``, an outbox notification and an Audit_Log entry.

**Notifications.** Every notification is written to ``escalation_notification`` in the same
transaction as the escalation, handed to the pluggable :class:`EscalationNotifier` after
commit, and retried by the delivery sweep (Beat, every 60 s) until accepted, so the 15-minute
targets hold if the process stops or the notifier fails. Delivery is at least once.

Lock order is Incident, then dispute, as in the Routing_Engine; sweeps lock with
``FOR UPDATE SKIP LOCKED`` so concurrent runs never escalate an Incident twice.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from sqlalchemy import Connection, Row, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.config import RANGE_FIELDS, repair_sla_field
from roadfix_common.domain import (
    DomainModel,
    EscalationRecipient,
    EscalationTier,
    IncidentStatus,
    OwnershipDisputeStatus,
    Severity,
)
from roadfix_common.events import IncidentStatusChanged, StatusChangeCause
from roadfix_common.working_days import WorkingDayCalendar
from roadfix_escalation.timeline import (
    ACKNOWLEDGEMENT_SLA_FIELD,
    DISPUTE_ESCALATION_WORKING_DAYS,
    FINAL_LEVEL,
    dispute_escalation_due_at,
    due_tiers,
    is_sla_breached,
    repair_sla_due_at,
    repair_sla_hours,
    tier_due_at,
)

logger = logging.getLogger(__name__)

ESCALATION_ACTOR = "escalation_service"
INCIDENT_RECORD_TYPE = "incident"
DISPUTE_RECORD_TYPE = "ownership_dispute"
ESCALATION_QUEUE_RECORD_TYPE = "war_room_escalation_queue"
NOTIFICATION_DEADLINE = timedelta(minutes=15)
"""Requirements 8.2-8.5: escalation and SLA_Breach actions within 15 minutes of the deadline."""
DEFAULT_BATCH_SIZE = 200
_LAST_ERROR_MAX = 1000

ACKNOWLEDGEABLE_STATUSES: frozenset[IncidentStatus] = frozenset({IncidentStatus.ASSIGNED, IncidentStatus.SCHEDULED})
BREACH_STATUSES: tuple[IncidentStatus, ...] = (
    IncidentStatus.VERIFIED,
    IncidentStatus.ASSIGNED,
    IncidentStatus.SCHEDULED,
)
"""Incidents that have not reached ``repaired`` (and are not rejected) and have a ``verified_at``."""

_TIER_RECIPIENT = {
    EscalationTier.ROADS_MANAGER: EscalationRecipient.ROADS_MANAGER,
    EscalationTier.HEAD_OF_DEPARTMENT: EscalationRecipient.HEAD_OF_DEPARTMENT,
    EscalationTier.WAR_ROOM: EscalationRecipient.WAR_ROOM,
}


# --- Results and errors -------------------------------------------------------------------------


class Acknowledgement(DomainModel):
    incident_id: UUID
    authority_id: str
    assigned_at: datetime
    acknowledged_at: datetime
    acknowledged_by: str
    escalation_tier: EscalationTier | None
    """Highest tier the assignment had reached when it was acknowledged."""
    already_acknowledged: bool = False
    """``True`` when the assignment had been acknowledged before this request."""


class EscalationRecord(DomainModel):
    tier: EscalationTier
    authority_id: str
    assigned_at: datetime
    acknowledgement_sla_hours: int
    due_at: datetime
    escalated_at: datetime


class IncidentEscalationStatus(DomainModel):
    """The acknowledgement, escalation and SLA_Breach state of an Incident's current assignment."""

    incident_id: UUID
    status: IncidentStatus
    authority_id: str | None
    assigned_at: datetime | None
    acknowledgement_sla_hours: int | None
    acknowledged_at: datetime | None
    acknowledged_by: str | None
    escalation_tier: EscalationTier | None
    """Highest tier reached by the current assignment (the escalation mark, 8.2-8.4)."""
    next_tier_due_at: datetime | None
    """When the next tier falls due if the assignment stays unacknowledged."""
    escalations: tuple[EscalationRecord, ...]
    sla_breach_marked_at: datetime | None
    sla_breach_repair_due_at: datetime | None


class WarRoomEscalationItem(DomainModel):
    incident_id: UUID
    authority_id: str
    severity: Severity | None
    assigned_at: datetime
    acknowledgement_sla_hours: int
    escalated_at: datetime
    due_at: datetime


class WarRoomEscalationQueue(DomainModel):
    """Unacknowledged Incidents escalated to the War_Room (8.4), oldest escalation first."""

    total: int
    items: tuple[WarRoomEscalationItem, ...]


@dataclass(frozen=True, slots=True)
class AcknowledgementSweepResult:
    roads_manager: int = 0
    head_of_department: int = 0
    war_room: int = 0
    cancelled_notifications: int = 0

    def __add__(self, other: AcknowledgementSweepResult) -> AcknowledgementSweepResult:
        return AcknowledgementSweepResult(
            self.roads_manager + other.roads_manager,
            self.head_of_department + other.head_of_department,
            self.war_room + other.war_room,
            self.cancelled_notifications + other.cancelled_notifications,
        )


@dataclass(frozen=True, slots=True)
class BreachSweepResult:
    marked: int = 0


@dataclass(frozen=True, slots=True)
class DisputeEscalationSweepResult:
    escalated: int = 0


@dataclass(frozen=True, slots=True)
class NotificationSweepResult:
    delivered: int = 0
    failed: int = 0
    overdue: int = 0
    """Notifications still pending 15 minutes after the deadline that triggered them."""


class EscalationError(Exception):
    """Base of the Escalation_Service refusals."""


class IncidentNotFound(EscalationError, LookupError):
    def __init__(self, incident_id: UUID) -> None:
        super().__init__(f"Incident {incident_id} does not exist")


class IncidentNotAcknowledgeable(EscalationError):
    def __init__(self, incident_id: UUID, status: str) -> None:
        super().__init__(f"Incident {incident_id} is {status}; only an assigned or scheduled Incident is acknowledged")


# --- Notifications ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EscalationNotification:
    """One notification owed by the Escalation_Service, as stored in the outbox."""

    notification_id: int
    recipient: EscalationRecipient
    authority_id: str | None
    """The Authority whose Roads_Manager or head of department is notified; ``None`` for the War_Room."""
    incident_id: UUID
    due_at: datetime
    """The deadline that triggered the notification."""
    created_at: datetime
    tier: EscalationTier | None
    """The acknowledgement escalation tier, or ``None`` for an ownership dispute escalation."""
    ownership_dispute_id: UUID | None


@runtime_checkable
class EscalationNotifier(Protocol):
    """Delivers escalation notifications (the Notification_Service once task 14.3 provides it).

    Raise to leave the notification pending; the delivery sweep retries it. Ignore a repeated
    :attr:`EscalationNotification.notification_id` (delivery is at least once).
    """

    def notify(self, notification: EscalationNotification) -> None: ...


class InMemoryEscalationNotifier:
    """Keeps delivered notifications in :attr:`notifications`; the default and the test double."""

    def __init__(self) -> None:
        self.notifications: list[EscalationNotification] = []

    def notify(self, notification: EscalationNotification) -> None:
        self.notifications.append(notification)


# --- SQL ----------------------------------------------------------------------------------------


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_ASSIGNED = _literal(IncidentStatus.ASSIGNED.value)
_OPEN_DISPUTE = _literal(OwnershipDisputeStatus.OPEN.value)
_BREACH_STATUSES = ", ".join(_literal(s.value) for s in BREACH_STATUSES)
_ACK_HOURS = f"(i.config_snapshot->>{_literal(ACKNOWLEDGEMENT_SLA_FIELD)})::int"
_REPAIR_DEFAULTS = " ".join(
    f"WHEN {_literal(s.value)} THEN {RANGE_FIELDS[repair_sla_field(s)].default}"
    for s in Severity
    if RANGE_FIELDS[repair_sla_field(s)].default is not None
)
_REPAIR_HOURS = (
    "COALESCE((i.config_snapshot->>('repair_sla_' || lower(i.severity) || '_hours'))::int,"
    f" CASE i.severity {_REPAIR_DEFAULTS} END)"
)
_CURRENT = "e.incident_id = i.id AND e.authority_id = i.authority_id AND e.assigned_at = i.assigned_at"
_ACKNOWLEDGED = (
    "EXISTS (SELECT 1 FROM incident_acknowledgement a"
    " WHERE a.incident_id = i.id AND a.authority_id = i.authority_id AND a.assigned_at = i.assigned_at)"
)

_LOCK_INCIDENT = text(
    "SELECT id, status, severity, authority_id, assigned_at, verified_at, config_snapshot,"
    " sla_breach_marked_at, sla_breach_repair_due_at FROM incident WHERE id = :id FOR UPDATE"
)
_READ_INCIDENT = text(
    "SELECT id, status, severity, authority_id, assigned_at, verified_at, config_snapshot,"
    " sla_breach_marked_at, sla_breach_repair_due_at FROM incident WHERE id = :id"
)
_ACKNOWLEDGEMENT = text(
    "SELECT acknowledged_at, acknowledged_by FROM incident_acknowledgement"
    " WHERE incident_id = :id AND authority_id = :authority_id AND assigned_at = :assigned_at"
)
_INSERT_ACKNOWLEDGEMENT = text(
    "INSERT INTO incident_acknowledgement (incident_id, authority_id, assigned_at, acknowledged_at, acknowledged_by)"
    " VALUES (:id, :authority_id, :assigned_at, :now, :actor)"
)
_ESCALATIONS = text(
    "SELECT tier, level, authority_id, assigned_at, acknowledgement_sla_hours, due_at, escalated_at"
    " FROM incident_escalation WHERE incident_id = :id AND authority_id = :authority_id AND assigned_at = :assigned_at"
    " ORDER BY level"
)
_LOCK_DUE_ESCALATIONS = text(
    f"""
    SELECT i.id, i.authority_id, i.assigned_at, {_ACK_HOURS} AS ack_hours, cur.level
    FROM incident i
    CROSS JOIN LATERAL (
        SELECT COALESCE(max(e.level), 0) AS level FROM incident_escalation e WHERE {_CURRENT}
    ) cur
    WHERE i.status = {_ASSIGNED}
      AND i.authority_id IS NOT NULL AND i.assigned_at IS NOT NULL
      AND {_ACK_HOURS} >= 1
      AND cur.level < {FINAL_LEVEL}
      AND i.assigned_at + make_interval(hours => {_ACK_HOURS} * (cur.level + 1)) <= :now
      AND NOT {_ACKNOWLEDGED}
      AND NOT (i.id = ANY(CAST(:seen AS uuid[])))
    ORDER BY i.assigned_at, i.id
    LIMIT :limit
    FOR UPDATE OF i SKIP LOCKED
    """
)
_INSERT_ESCALATION = text(
    """
    INSERT INTO incident_escalation
        (incident_id, authority_id, assigned_at, tier, level, acknowledgement_sla_hours, due_at, escalated_at)
    VALUES (:incident_id, :authority_id, :assigned_at, :tier, :level, :hours, :due_at, :now)
    RETURNING id
    """
)
_INSERT_NOTIFICATION = text(
    """
    INSERT INTO escalation_notification
        (incident_escalation_id, ownership_dispute_id, recipient, authority_id, due_at, created_at)
    VALUES (:escalation_id, :dispute_id, :recipient, :authority_id, :due_at, :now)
    RETURNING id
    """
)
_CANCEL_SUPERSEDED = text(
    """
    UPDATE escalation_notification AS n SET cancelled_at = :now
    FROM incident_escalation e JOIN incident i ON i.id = e.incident_id
    WHERE n.incident_escalation_id = e.id
      AND n.delivered_at IS NULL AND n.cancelled_at IS NULL
      AND (i.authority_id IS DISTINCT FROM e.authority_id OR i.assigned_at IS DISTINCT FROM e.assigned_at)
      AND (:all OR i.id = CAST(:incident_id AS uuid))
    RETURNING n.id, n.recipient, e.incident_id, e.authority_id AS previous_authority_id, e.assigned_at,
              e.tier, i.authority_id, i.assigned_at AS current_assigned_at
    """
)
_LOCK_DUE_BREACHES = text(
    f"""
    SELECT i.id, i.status, i.severity, i.authority_id, i.verified_at, {_REPAIR_HOURS} AS hours
    FROM incident i
    WHERE i.sla_breach_marked_at IS NULL
      AND i.status IN ({_BREACH_STATUSES})
      AND i.verified_at IS NOT NULL AND i.severity IS NOT NULL
      AND {_REPAIR_HOURS} >= 1
      AND i.verified_at + make_interval(hours => {_REPAIR_HOURS}) <= :now
      AND NOT (i.id = ANY(CAST(:seen AS uuid[])))
    ORDER BY i.verified_at, i.id
    LIMIT :limit
    FOR UPDATE OF i SKIP LOCKED
    """
)
_MARK_BREACH = text(
    "UPDATE incident SET sla_breach_marked_at = :now, sla_breach_repair_due_at = :due_at, updated_at = :now"
    " WHERE id = :id AND sla_breach_marked_at IS NULL"
)
_LOCK_DISPUTE_CANDIDATES = text(
    f"""
    SELECT d.id, d.incident_id, d.disputing_authority_id, d.proposed_authority_id, d.created_at
    FROM ownership_dispute d
    WHERE d.status = {_OPEN_DISPUTE} AND d.escalated_at IS NULL AND d.created_at <= :cutoff
      AND NOT (d.id = ANY(CAST(:seen AS uuid[])))
    ORDER BY d.created_at, d.id
    LIMIT :limit
    FOR UPDATE OF d SKIP LOCKED
    """
)
_MARK_DISPUTE_ESCALATED = text("UPDATE ownership_dispute SET escalated_at = :now WHERE id = :id")
_QUEUE_FROM = f"""
    FROM incident i JOIN incident_escalation e ON {_CURRENT} AND e.level = {FINAL_LEVEL}
    WHERE i.status = {_ASSIGNED} AND NOT {_ACKNOWLEDGED}
"""
_QUEUE_COUNT = text(f"SELECT count(*) {_QUEUE_FROM}")
_QUEUE = text(
    f"""
    SELECT i.id, i.authority_id, i.severity, i.assigned_at, e.acknowledgement_sla_hours, e.escalated_at, e.due_at
    {_QUEUE_FROM}
    ORDER BY e.escalated_at, i.id
    LIMIT :limit OFFSET :offset
    """
)
_LOCK_PENDING_NOTIFICATIONS = text(
    """
    SELECT n.id, n.recipient, n.authority_id, n.due_at, n.created_at, n.ownership_dispute_id,
           e.tier, COALESCE(e.incident_id, d.incident_id) AS incident_id
    FROM escalation_notification n
    LEFT JOIN incident_escalation e ON e.id = n.incident_escalation_id
    LEFT JOIN ownership_dispute d ON d.id = n.ownership_dispute_id
    LEFT JOIN incident i ON i.id = e.incident_id
    WHERE n.delivered_at IS NULL AND n.cancelled_at IS NULL
      AND (e.id IS NULL OR (i.authority_id = e.authority_id AND i.assigned_at = e.assigned_at))
      AND (:all OR n.id = ANY(CAST(:ids AS bigint[])))
      AND NOT (n.id = ANY(CAST(:seen AS bigint[])))
    ORDER BY n.created_at, n.id
    LIMIT :limit
    FOR UPDATE OF n SKIP LOCKED
    """
)
_MARK_DELIVERED = text(
    "UPDATE escalation_notification SET delivered_at = :now, attempts = attempts + 1, last_error = NULL WHERE id = :id"
)
_MARK_FAILED = text("UPDATE escalation_notification SET attempts = attempts + 1, last_error = :error WHERE id = :id")
_OVERDUE = text(
    "SELECT count(*) FROM escalation_notification WHERE delivered_at IS NULL AND cancelled_at IS NULL AND due_at <= :cutoff"
)


def _severity(value: str | None) -> Severity | None:
    return None if value is None else Severity(value)


def _tier_of_level(level: int) -> EscalationTier | None:
    return None if level == 0 else EscalationTier.of_level(level)


# --- Service ------------------------------------------------------------------------------------


class EscalationService:
    """Acknowledgements, the escalation and SLA_Breach timers and their notifications."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        notifier: EscalationNotifier | None = None,
        calendar: WorkingDayCalendar | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._factory = factory
        self._access = access
        self.notifier: EscalationNotifier = notifier if notifier is not None else InMemoryEscalationNotifier()
        self.calendar = calendar if calendar is not None else WorkingDayCalendar()
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    def _now(self) -> datetime:
        return self.audit.clock.now()

    # --- Acknowledgement (8.2) --------------------------------------------------------------

    def acknowledge(self, principal: Principal, incident_id: UUID) -> Acknowledgement:
        """Acknowledge the Incident's current assignment; stops its acknowledgement escalation.

        Raises ``AccessDenied`` (not a Triage_Officer or Roads_Manager of the assigned
        Authority), :class:`IncidentNotFound`, :class:`IncidentNotAcknowledgeable` or
        ``AuditWriteError`` (nothing is changed).
        """
        permission = Permission.INCIDENT_ACKNOWLEDGE
        self._access.require(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id)))
        # A plain transaction: a repeated acknowledgement changes nothing and writes no entry;
        # a new one appends its Audit_Log entry in the same transaction (rolled back together).
        with self._factory() as session, session.begin():
            connection = session.connection()
            row = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
            if row is None:
                raise IncidentNotFound(incident_id)
            scope = ResourceScope(authority_id=row.authority_id)
            self._access.authorize(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id), scope))
            if (
                IncidentStatus(row.status) not in ACKNOWLEDGEABLE_STATUSES
                or row.authority_id is None
                or row.assigned_at is None
            ):
                raise IncidentNotAcknowledgeable(incident_id, row.status)
            key = {"id": incident_id, "authority_id": row.authority_id, "assigned_at": row.assigned_at}
            escalations = connection.execute(_ESCALATIONS, key).all()
            reached = EscalationTier(escalations[-1].tier) if escalations else None
            existing = connection.execute(_ACKNOWLEDGEMENT, key).one_or_none()
            if existing is not None:
                return Acknowledgement(
                    incident_id=incident_id,
                    authority_id=row.authority_id,
                    assigned_at=row.assigned_at,
                    acknowledged_at=existing.acknowledged_at,
                    acknowledged_by=existing.acknowledged_by,
                    escalation_tier=reached,
                    already_acknowledged=True,
                )
            now = self._now()
            connection.execute(_INSERT_ACKNOWLEDGEMENT, {**key, "now": now, "actor": principal.subject})
            self.audit.append(
                connection,
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CHANGE,
                    record_type=INCIDENT_RECORD_TYPE,
                    record_id=str(incident_id),
                    previous_value={"acknowledged_at": None, "escalation_tier": reached},
                    new_value={
                        "acknowledged_at": now,
                        "acknowledged_by": principal.subject,
                        "authority_id": row.authority_id,
                        "assigned_at": row.assigned_at,
                        "escalation_tier": reached,
                    },
                )
            )
        return Acknowledgement(
            incident_id=incident_id,
            authority_id=row.authority_id,
            assigned_at=row.assigned_at,
            acknowledged_at=now,
            acknowledged_by=principal.subject,
            escalation_tier=reached,
        )

    # --- Reads ------------------------------------------------------------------------------

    def incident_status(self, principal: Principal, incident_id: UUID) -> IncidentEscalationStatus:
        """The Incident's acknowledgement, escalation tier and SLA_Breach (``incident:read``)."""
        permission = Permission.INCIDENT_READ
        self._access.require(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id)))
        with self._factory() as session, session.begin():
            connection = session.connection()
            row = connection.execute(_READ_INCIDENT, {"id": incident_id}).one_or_none()
            if row is None:
                raise IncidentNotFound(incident_id)
            scope = ResourceScope(authority_id=row.authority_id)
            self._access.authorize(principal, permission, ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id), scope))
            ack = escalations = None
            if row.authority_id is not None and row.assigned_at is not None:
                key = {"id": incident_id, "authority_id": row.authority_id, "assigned_at": row.assigned_at}
                ack = connection.execute(_ACKNOWLEDGEMENT, key).one_or_none()
                escalations = connection.execute(_ESCALATIONS, key).all()
        records = tuple(
            EscalationRecord(
                tier=EscalationTier(e.tier),
                authority_id=e.authority_id,
                assigned_at=e.assigned_at,
                acknowledgement_sla_hours=e.acknowledgement_sla_hours,
                due_at=e.due_at,
                escalated_at=e.escalated_at,
            )
            for e in escalations or ()
        )
        hours = (row.config_snapshot or {}).get(ACKNOWLEDGEMENT_SLA_FIELD) if row.assigned_at is not None else None
        reached = records[-1].tier if records else None
        reached_level = 0 if reached is None else reached.level
        next_due = None
        if hours and ack is None and row.status == IncidentStatus.ASSIGNED.value and reached_level < FINAL_LEVEL:
            next_due = tier_due_at(row.assigned_at, hours, EscalationTier.of_level(reached_level + 1))
        return IncidentEscalationStatus(
            incident_id=incident_id,
            status=IncidentStatus(row.status),
            authority_id=row.authority_id,
            assigned_at=row.assigned_at,
            acknowledgement_sla_hours=hours,
            acknowledged_at=None if ack is None else ack.acknowledged_at,
            acknowledged_by=None if ack is None else ack.acknowledged_by,
            escalation_tier=reached,
            next_tier_due_at=next_due,
            escalations=records,
            sla_breach_marked_at=row.sla_breach_marked_at,
            sla_breach_repair_due_at=row.sla_breach_repair_due_at,
        )

    def war_room_queue(self, principal: Principal, *, limit: int = 100, offset: int = 0) -> WarRoomEscalationQueue:
        """The War_Room escalation queue (8.4) for War_Room_Operators (``escalation:read``)."""
        self._access.require(principal, Permission.ESCALATION_READ, ResourceRef(ESCALATION_QUEUE_RECORD_TYPE, "all"))
        with self._factory() as session, session.begin():
            connection = session.connection()
            total = connection.execute(_QUEUE_COUNT).scalar_one()
            rows = connection.execute(_QUEUE, {"limit": limit, "offset": offset}).all()
        items = tuple(
            WarRoomEscalationItem(
                incident_id=r.id,
                authority_id=r.authority_id,
                severity=_severity(r.severity),
                assigned_at=r.assigned_at,
                acknowledgement_sla_hours=r.acknowledgement_sla_hours,
                escalated_at=r.escalated_at,
                due_at=r.due_at,
            )
            for r in rows
        )
        return WarRoomEscalationQueue(total=total, items=items)

    # --- Acknowledgement escalation timer (8.2-8.4, 8.7) ------------------------------------

    def escalate_unacknowledged(self) -> AcknowledgementSweepResult:
        """Escalate every unacknowledged assignment whose next tier is due; cancel superseded ones first."""
        result = AcknowledgementSweepResult(cancelled_notifications=self.cancel_superseded())
        seen: list[UUID] = []
        while True:
            notification_ids: list[int] = []
            counts: dict[EscalationTier, int] = defaultdict(int)
            with self._factory() as session, session.begin():
                connection = session.connection()
                now = self._now()
                rows = connection.execute(
                    _LOCK_DUE_ESCALATIONS, {"now": now, "seen": seen, "limit": self._batch_size}
                ).all()
                for row in rows:
                    seen.append(row.id)
                    for tier, due in due_tiers(row.assigned_at, row.ack_hours, row.level, now):
                        notification_ids.append(self._escalate(connection, row, tier, due, now))
                        counts[tier] += 1
            result = result + AcknowledgementSweepResult(
                counts[EscalationTier.ROADS_MANAGER],
                counts[EscalationTier.HEAD_OF_DEPARTMENT],
                counts[EscalationTier.WAR_ROOM],
            )
            self._deliver_after_commit(notification_ids)
            if len(rows) < self._batch_size:
                break
        return result

    def _escalate(self, connection: Connection, row: Row[Any], tier: EscalationTier, due: datetime, now: datetime) -> int:
        escalation_id = connection.execute(
            _INSERT_ESCALATION,
            {
                "incident_id": row.id,
                "authority_id": row.authority_id,
                "assigned_at": row.assigned_at,
                "tier": tier.value,
                "level": tier.level,
                "hours": row.ack_hours,
                "due_at": due,
                "now": now,
            },
        ).scalar_one()
        recipient = _TIER_RECIPIENT[tier]
        authority = None if recipient is EscalationRecipient.WAR_ROOM else row.authority_id
        notification_id = self._queue_notification(connection, recipient, authority, due, now, escalation_id=escalation_id)
        self.audit.append(
            connection,
            AuditRecord(
                actor=ESCALATION_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(row.id),
                previous_value={"escalation_tier": _tier_of_level(tier.level - 1)},
                new_value={
                    "escalation_tier": tier,
                    "authority_id": row.authority_id,
                    "assigned_at": row.assigned_at,
                    "acknowledgement_sla_hours": row.ack_hours,
                    "due_at": due,
                    "notify": recipient,
                    "war_room_escalation_queue": tier is EscalationTier.WAR_ROOM,
                },
            ),
        )
        return notification_id

    def cancel_superseded(self, incident_id: UUID | None = None) -> int:
        """Cancel pending notifications of assignments replaced by a reassignment (8.7).

        Limited to ``incident_id`` when given. Writes one Audit_Log entry per Incident.
        """
        with self._factory() as session, session.begin():
            connection = session.connection()
            now = self._now()
            rows = connection.execute(
                _CANCEL_SUPERSEDED, {"now": now, "all": incident_id is None, "incident_id": incident_id}
            ).all()
            by_incident: dict[UUID, list[Row[Any]]] = defaultdict(list)
            for row in rows:
                by_incident[row.incident_id].append(row)
            for incident, cancelled in by_incident.items():
                first = cancelled[0]
                self.audit.append(
                    connection,
                    AuditRecord(
                        actor=ESCALATION_ACTOR,
                        action_type=AuditActionType.CHANGE,
                        record_type=INCIDENT_RECORD_TYPE,
                        record_id=str(incident),
                        previous_value={
                            "authority_id": first.previous_authority_id,
                            "pending_escalation_notifications": sorted(r.id for r in cancelled),
                        },
                        new_value={
                            "authority_id": first.authority_id,
                            "assigned_at": first.current_assigned_at,
                            "cancelled_escalation_notifications": sorted(r.id for r in cancelled),
                            "reason": "reassigned to a different Authority",
                        },
                    ),
                )
        return len(rows)

    # --- SLA_Breach timer (8.5) -------------------------------------------------------------

    def mark_sla_breaches(self) -> BreachSweepResult:
        """Mark every unrepaired Incident whose repair SLA has expired since verification."""
        marked = 0
        seen: list[UUID] = []
        while True:
            with self._factory() as session, session.begin():
                connection = session.connection()
                now = self._now()
                rows = connection.execute(_LOCK_DUE_BREACHES, {"now": now, "seen": seen, "limit": self._batch_size}).all()
                for row in rows:
                    seen.append(row.id)
                    due = repair_sla_due_at(row.verified_at, row.hours)
                    self._mark_breach(connection, row, row.hours, due, now, repaired_at=None)
                    marked += 1
            if len(rows) < self._batch_size:
                break
        return BreachSweepResult(marked=marked)

    def record_repair(self, incident_id: UUID, repaired_at: datetime) -> bool:
        """Mark the SLA_Breach of an Incident repaired at or after its repair SLA deadline.

        For a repair the sweep had not yet seen (8.5). Returns ``True`` if a mark was written.
        """
        with self._factory() as session, session.begin():
            connection = session.connection()
            row = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
            if row is None or row.sla_breach_marked_at is not None or row.verified_at is None or row.severity is None:
                return False
            hours = repair_sla_hours(row.config_snapshot, Severity(row.severity))
            if hours is None or not is_sla_breached(row.verified_at, hours, now=self._now(), repaired_at=repaired_at):
                return False
            due = repair_sla_due_at(row.verified_at, hours)
            self._mark_breach(connection, row, hours, due, self._now(), repaired_at=repaired_at)
        return True

    def _mark_breach(
        self,
        connection: Connection,
        row: Row[Any],
        hours: int,
        due: datetime,
        now: datetime,
        *,
        repaired_at: datetime | None,
    ) -> None:
        connection.execute(_MARK_BREACH, {"id": row.id, "now": now, "due_at": due})
        new_value: dict[str, Any] = {
            "sla_breach_marked_at": now,
            "sla_breach_repair_due_at": due,
            "repair_sla_hours": hours,
            "severity": row.severity,
            "verified_at": row.verified_at,
            "status": row.status,
            "authority_id": row.authority_id,
        }
        if repaired_at is not None:
            new_value["repaired_at"] = repaired_at
        self.audit.append(
            connection,
            AuditRecord(
                actor=ESCALATION_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(row.id),
                previous_value={"sla_breach_marked_at": None},
                new_value=new_value,
            ),
        )

    # --- Ownership dispute escalation (6.10) ------------------------------------------------

    def escalate_disputes(self) -> DisputeEscalationSweepResult:
        """Escalate every open dispute 5 working days after its creation to the War_Room head."""
        escalated = 0
        seen: list[UUID] = []
        while True:
            notification_ids: list[int] = []
            with self._factory() as session, session.begin():
                connection = session.connection()
                now = self._now()
                # 5 working days are never fewer than 5 calendar days.
                cutoff = now - timedelta(days=DISPUTE_ESCALATION_WORKING_DAYS)
                rows = connection.execute(
                    _LOCK_DISPUTE_CANDIDATES, {"cutoff": cutoff, "seen": seen, "limit": self._batch_size}
                ).all()
                for row in rows:
                    seen.append(row.id)
                    due = dispute_escalation_due_at(row.created_at, self.calendar)
                    if due > now:
                        continue
                    connection.execute(_MARK_DISPUTE_ESCALATED, {"id": row.id, "now": now})
                    notification_ids.append(
                        self._queue_notification(
                            connection, EscalationRecipient.WAR_ROOM_HEAD, None, due, now, dispute_id=row.id
                        )
                    )
                    self.audit.append(
                        connection,
                        AuditRecord(
                            actor=ESCALATION_ACTOR,
                            action_type=AuditActionType.CHANGE,
                            record_type=DISPUTE_RECORD_TYPE,
                            record_id=str(row.id),
                            previous_value={"escalated_at": None},
                            new_value={
                                "escalated_at": now,
                                "escalated_to": EscalationRecipient.WAR_ROOM_HEAD,
                                "due_at": due,
                                "working_days": DISPUTE_ESCALATION_WORKING_DAYS,
                                "incident_id": row.incident_id,
                                "disputing_authority_id": row.disputing_authority_id,
                                "proposed_authority_id": row.proposed_authority_id,
                            },
                        ),
                    )
                    escalated += 1
            self._deliver_after_commit(notification_ids)
            if len(rows) < self._batch_size:
                break
        return DisputeEscalationSweepResult(escalated=escalated)

    # --- Status-change subscriber -----------------------------------------------------------

    def on_status_changed(self, event: IncidentStatusChanged) -> None:
        """Mark a late repair (8.5) and cancel a superseded assignment's notifications (8.7)."""
        if event.new_status is IncidentStatus.REPAIRED:
            self.record_repair(event.incident_id, event.changed_at)
        elif event.cause is StatusChangeCause.OWNERSHIP_DISPUTE_REASSIGNED:
            self.cancel_superseded(event.incident_id)

    # --- Notification delivery --------------------------------------------------------------

    @staticmethod
    def _queue_notification(
        connection: Connection,
        recipient: EscalationRecipient,
        authority_id: str | None,
        due: datetime,
        now: datetime,
        *,
        escalation_id: int | None = None,
        dispute_id: UUID | None = None,
    ) -> int:
        return connection.execute(
            _INSERT_NOTIFICATION,
            {
                "escalation_id": escalation_id,
                "dispute_id": dispute_id,
                "recipient": recipient.value,
                "authority_id": authority_id,
                "due_at": due,
                "now": now,
            },
        ).scalar_one()

    def deliver_notifications(self, ids: Sequence[int] | None = None) -> NotificationSweepResult:
        """Hand pending notifications to the notifier (all pending ones, or only ``ids``).

        Notifications of a superseded assignment are never handed over. A refused notification
        stays pending with the error for the next sweep; each is tried once per call.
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
                        logger.warning("escalation notification %s not delivered", row.id, exc_info=True)
                        error = f"{type(exc).__name__}: {exc}"[:_LAST_ERROR_MAX]
                        connection.execute(_MARK_FAILED, {"id": row.id, "error": error})
                        failed += 1
                        continue
                    connection.execute(_MARK_DELIVERED, {"id": row.id, "now": self._now()})
                    delivered += 1
                overdue = connection.execute(_OVERDUE, {"cutoff": self._now() - NOTIFICATION_DEADLINE}).scalar_one()
            if len(rows) < self._batch_size:
                break
        if overdue:
            logger.warning("%d escalation notification(s) pending past the 15-minute target", overdue)
        return NotificationSweepResult(delivered=delivered, failed=failed, overdue=overdue)

    @staticmethod
    def _notification(row: Row[Any]) -> EscalationNotification:
        return EscalationNotification(
            notification_id=row.id,
            recipient=EscalationRecipient(row.recipient),
            authority_id=row.authority_id,
            incident_id=row.incident_id,
            due_at=row.due_at,
            created_at=row.created_at,
            tier=None if row.tier is None else EscalationTier(row.tier),
            ownership_dispute_id=row.ownership_dispute_id,
        )

    def _deliver_after_commit(self, ids: Sequence[int]) -> None:
        """Deliver right after commit; on any failure the sweep delivers within the target."""
        if not ids:
            return
        try:
            self.deliver_notifications(ids)
        except Exception:
            logger.exception("could not deliver escalation notifications %s; the sweep will", list(ids))


__all__ = [
    "ACKNOWLEDGEABLE_STATUSES",
    "BREACH_STATUSES",
    "DEFAULT_BATCH_SIZE",
    "DISPUTE_RECORD_TYPE",
    "ESCALATION_ACTOR",
    "ESCALATION_QUEUE_RECORD_TYPE",
    "INCIDENT_RECORD_TYPE",
    "NOTIFICATION_DEADLINE",
    "Acknowledgement",
    "AcknowledgementSweepResult",
    "BreachSweepResult",
    "DisputeEscalationSweepResult",
    "EscalationError",
    "EscalationNotification",
    "EscalationNotifier",
    "EscalationRecord",
    "EscalationService",
    "InMemoryEscalationNotifier",
    "IncidentEscalationStatus",
    "IncidentNotAcknowledgeable",
    "IncidentNotFound",
    "NotificationSweepResult",
    "WarRoomEscalationItem",
    "WarRoomEscalationQueue",
]
