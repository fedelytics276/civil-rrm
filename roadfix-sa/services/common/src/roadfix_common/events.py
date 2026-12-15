"""Incident status-change events and the pluggable publisher that carries them (design AP-4).

Every service that changes an Incident's status emits one :class:`IncidentStatusChanged` per
change *after* the change and its Audit_Log entry have committed, so no event describes work
that was rolled back. Consumers include the Routing_Engine (routing on verification,
Requirement 6.2), the Notification_Service (Requirements 5.5, 13.1, 13.2) and the dashboard
aggregation worker (design: Roll-up aggregation model).

:class:`StatusChangePublisher` is the interface services depend on.

* :class:`InMemoryStatusChangeBus` delivers events in-process to subscribed handlers and keeps
  them in :attr:`~InMemoryStatusChangeBus.events`. It is the default until the Event_Bus
  exists, and the test double afterwards.
* The Event_Bus (Kafka, task 17.1) provides another implementation that publishes
  :meth:`IncidentStatusChanged.to_message` keyed by :attr:`~IncidentStatusChanged.incident_id`.

**Delivery.** Publishing happens after commit, so a process that stops between the commit and
the publish loses the event. The Audit_Log entry named by
:attr:`~IncidentStatusChanged.audit_entry_id` is the durable record of the change, and
consumers with a deadline (the Routing_Engine's 5 minutes) also sweep for Incidents in the
state they act on, as the geographic assignment job does. Consumers must be idempotent on
:attr:`~IncidentStatusChanged.event_id`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

from roadfix_common.domain.enums import IncidentStatus, RejectionReason, Severity

logger = logging.getLogger(__name__)

INCIDENT_STATUS_CHANGED = "incident.status_changed"
"""Event type name; the Event_Bus topic of task 17.1."""


class StatusChangeCause(StrEnum):
    """The Platform action that changed the status."""

    VERIFIED = "verified"
    REJECTED = "rejected"
    MERGED = "merged as duplicate"
    ROUTED = "routed"
    """The Routing_Engine assigned the Incident to the owner of the nearest Road_Segment (6.2)."""
    WAR_ROOM_ASSIGNED = "war room assignment"
    """A War_Room_Operator assigned the Incident from the War_Room triage queue (6.5)."""
    OWNERSHIP_DISPUTE_REASSIGNED = "ownership dispute reassignment"
    """A War_Room_Operator resolved an ownership dispute in favour of another Authority (6.8).
    The previous status may already be ``assigned``; the Authority is what changed."""
    WORK_ORDER_CREATED = "work order created"
    """A Roads_Manager put the Incident on a new Work_Order, which set it ``scheduled`` (10.1)."""
    WORK_ORDER_CLOSED = "work order closed"
    """The Incident's Work_Order was closed with its repair evidence and cost, which set it
    ``repaired`` (10.7). The Escalation_Service marks a late repair (8.5) on this event."""
    CLOSED_WITHOUT_INSPECTION = "closed without inspection"
    """The QA_Service did not select the repaired Incident for inspection and closed it, starting
    its Warranty_Period on the Work_Order closure date (11.2)."""
    INSPECTION_PASSED = "inspection passed"
    """An Inspector passed the repair; the Incident is ``closed`` and its Warranty_Period runs (11.3)."""
    INSPECTION_FAILED = "inspection failed"
    """An Inspector failed the repair; the Incident is reopened ``assigned`` for rework by the
    original Contractor at R0 (11.4). The Waze_Connector republishes its hazard (26.1)."""


@dataclass(frozen=True, slots=True)
class IncidentStatusChanged:
    """One Incident status change, as recorded in the Audit_Log entry ``audit_entry_id``."""

    incident_id: UUID
    previous_status: IncidentStatus
    new_status: IncidentStatus
    changed_at: datetime
    """SAST time of the change (the Audit_Log entry's time, to the second)."""
    actor: str
    """User account identifier or Platform component that made the change."""
    cause: StatusChangeCause
    audit_entry_id: int
    authority_id: str | None = None
    """Authority the Incident is assigned to, if any (``None`` before routing)."""
    severity: Severity | None = None
    rejection_reason: RejectionReason | None = None
    surviving_incident_id: UUID | None = None
    """For a merge: the Incident that now holds this Incident's Reports and reporters."""
    work_order_id: UUID | None = None
    """For a Work_Order change: the Work_Order the Incident is on."""
    event_id: UUID = field(default_factory=uuid4)

    def to_message(self) -> dict[str, Any]:
        """JSON-ready payload for the Event_Bus."""
        return {
            "event_type": INCIDENT_STATUS_CHANGED,
            "event_id": str(self.event_id),
            "incident_id": str(self.incident_id),
            "previous_status": self.previous_status.value,
            "new_status": self.new_status.value,
            "changed_at": self.changed_at.isoformat(),
            "actor": self.actor,
            "cause": self.cause.value,
            "audit_entry_id": self.audit_entry_id,
            "authority_id": self.authority_id,
            "severity": None if self.severity is None else self.severity.value,
            "rejection_reason": None if self.rejection_reason is None else self.rejection_reason.value,
            "surviving_incident_id": None if self.surviving_incident_id is None else str(self.surviving_incident_id),
            "work_order_id": None if self.work_order_id is None else str(self.work_order_id),
        }


StatusChangeHandler = Callable[[IncidentStatusChanged], object]


@runtime_checkable
class StatusChangePublisher(Protocol):
    """Where services send Incident status changes once they have committed."""

    def publish(self, event: IncidentStatusChanged) -> None:
        """Deliver ``event``. Must not raise for a consumer's failure: the change is already saved."""
        ...


class InMemoryStatusChangeBus:
    """In-process :class:`StatusChangePublisher` with subscribers, for one process and for tests.

    Handlers run synchronously in subscription order. A failing handler is logged and does not
    stop the others or the publishing service.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handlers: list[StatusChangeHandler] = []
        self._events: list[IncidentStatusChanged] = []

    @property
    def events(self) -> tuple[IncidentStatusChanged, ...]:
        """Every event published so far, in publish order."""
        with self._lock:
            return tuple(self._events)

    def subscribe(self, handler: StatusChangeHandler) -> Callable[[], None]:
        """Call ``handler`` for each later event; returns a function that unsubscribes it."""
        with self._lock:
            self._handlers.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._handlers:
                    self._handlers.remove(handler)

        return unsubscribe

    def publish(self, event: IncidentStatusChanged) -> None:
        with self._lock:
            self._events.append(event)
            handlers = tuple(self._handlers)
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                logger.exception("status-change handler %r failed for event %s", handler, event.event_id)


__all__ = [
    "INCIDENT_STATUS_CHANGED",
    "IncidentStatusChanged",
    "InMemoryStatusChangeBus",
    "StatusChangeCause",
    "StatusChangeHandler",
    "StatusChangePublisher",
]
