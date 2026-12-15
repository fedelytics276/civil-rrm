"""Work_Order events and the pluggable publisher that carries them (design AP-4).

The Work_Order_Service emits these *after* the change and its Audit_Log entries have
committed, as :mod:`roadfix_common.events` does for Incident status changes:

* :class:`WorkOrderClosed`: a Work_Order was closed (Requirement 10.7). The QA_Service selects
  repairs for inspection and starts the Warranty_Period from it (11.1, 11.2); the
  Finance_Module records the repair costs as Spend split across Geographic_Units (12.4, 12.9);
  the Waze_Connector removes the Work_Order's planned closures (26.3). Each line carries what
  those consumers need without reading the Work_Order back.
* :class:`PlannedClosureRecorded`: a planned lane or road closure was recorded on a Work_Order
  (10.11); the Waze_Connector publishes it to Waze for Cities (26.3).

:class:`WorkOrderEventPublisher` is the interface services depend on.
:class:`InMemoryWorkOrderEventBus` is the in-process default and test double; the Event_Bus
(Kafka, task 17.1) provides another implementation that publishes ``to_message()`` keyed by
``work_order_id``. Delivery, durability and idempotence follow :mod:`roadfix_common.events`:
the Audit_Log entry named by ``audit_entry_id`` is the durable record, and consumers must be
idempotent on ``event_id``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

from roadfix_common.domain.enums import RepairMethod, Severity

logger = logging.getLogger(__name__)

WORK_ORDER_CLOSED = "work_order.closed"
"""Event type name of :class:`WorkOrderClosed`; the Event_Bus topic of task 17.1."""
PLANNED_CLOSURE_RECORDED = "work_order.planned_closure_recorded"
"""Event type name of :class:`PlannedClosureRecorded`."""


def _str(value: object | None) -> str | None:
    return None if value is None else str(value)


@dataclass(frozen=True, slots=True)
class WorkOrderClosedLine:
    """One repaired Incident of a closed Work_Order."""

    incident_id: UUID
    severity: Severity | None
    repair_method: RepairMethod
    area_m2: Decimal
    """Area repaired in square metres (0.01 to 1,000.00)."""
    repair_cost: Decimal
    """Repair cost in Rand (0.00 to 9,999,999.99)."""
    province_id: str | None = None
    municipality_id: str | None = None
    settlement_area_id: str | None = None
    """Geographic assignment of the Incident (all ``None`` while unlocated or pending)."""
    follow_up_incident_id: UUID | None = None
    """The follow-up Incident created for a temporary cold-mix repair (10.6)."""

    def to_message(self) -> dict[str, Any]:
        return {
            "incident_id": str(self.incident_id),
            "severity": None if self.severity is None else self.severity.value,
            "repair_method": self.repair_method.value,
            "temporary_repair": self.repair_method.is_temporary,
            "area_m2": str(self.area_m2),
            "repair_cost": str(self.repair_cost),
            "province_id": self.province_id,
            "municipality_id": self.municipality_id,
            "settlement_area_id": self.settlement_area_id,
            "follow_up_incident_id": _str(self.follow_up_incident_id),
        }


@dataclass(frozen=True, slots=True)
class WorkOrderClosed:
    """A Work_Order closed with its repair records and costs, as recorded in ``audit_entry_id``."""

    work_order_id: UUID
    authority_id: str
    contractor_id: UUID
    """The in-house team or Contractor that did the repairs."""
    in_house: bool
    closed_at: datetime
    """SAST time of the closure (the Audit_Log entry's time, to the second)."""
    closed_by: str
    audit_entry_id: int
    config_version: int
    """Version of the Authority configuration in force at Work_Order creation (18.5)."""
    lines: tuple[WorkOrderClosedLine, ...]
    """The repaired Incidents in Work_Order order."""
    planned_closure_ids: tuple[UUID, ...] = ()
    """Planned closures recorded on the Work_Order, to be removed from Waze for Cities (26.3)."""
    event_id: UUID = field(default_factory=uuid4)

    @property
    def total_cost(self) -> Decimal:
        return sum((line.repair_cost for line in self.lines), Decimal("0.00"))

    def to_message(self) -> dict[str, Any]:
        """JSON-ready payload for the Event_Bus. Amounts are decimal strings."""
        return {
            "event_type": WORK_ORDER_CLOSED,
            "event_id": str(self.event_id),
            "work_order_id": str(self.work_order_id),
            "authority_id": self.authority_id,
            "contractor_id": str(self.contractor_id),
            "in_house": self.in_house,
            "closed_at": self.closed_at.isoformat(),
            "closed_by": self.closed_by,
            "audit_entry_id": self.audit_entry_id,
            "config_version": self.config_version,
            "total_cost": str(self.total_cost),
            "lines": [line.to_message() for line in self.lines],
            "planned_closure_ids": [str(i) for i in self.planned_closure_ids],
        }


@dataclass(frozen=True, slots=True)
class PlannedClosureRecorded:
    """A planned lane or road closure recorded on a Work_Order (10.11, 26.3)."""

    closure_id: UUID
    work_order_id: UUID
    authority_id: str
    road_segment_id: str
    starts_at: datetime
    ends_at: datetime
    recorded_at: datetime
    recorded_by: str
    audit_entry_id: int
    event_id: UUID = field(default_factory=uuid4)

    def to_message(self) -> dict[str, Any]:
        return {
            "event_type": PLANNED_CLOSURE_RECORDED,
            "event_id": str(self.event_id),
            "closure_id": str(self.closure_id),
            "work_order_id": str(self.work_order_id),
            "authority_id": self.authority_id,
            "road_segment_id": self.road_segment_id,
            "starts_at": self.starts_at.isoformat(),
            "ends_at": self.ends_at.isoformat(),
            "recorded_at": self.recorded_at.isoformat(),
            "recorded_by": self.recorded_by,
            "audit_entry_id": self.audit_entry_id,
        }


WorkOrderEvent = WorkOrderClosed | PlannedClosureRecorded
WorkOrderEventHandler = Callable[[WorkOrderEvent], object]


@runtime_checkable
class WorkOrderEventPublisher(Protocol):
    """Where the Work_Order_Service sends Work_Order events once they have committed."""

    def publish(self, event: WorkOrderEvent) -> None:
        """Deliver ``event``. Must not raise for a consumer's failure: the change is already saved."""
        ...


class InMemoryWorkOrderEventBus:
    """In-process :class:`WorkOrderEventPublisher` with subscribers, for one process and for tests.

    Handlers run synchronously in subscription order. A failing handler is logged and does not
    stop the others or the publishing service.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handlers: list[WorkOrderEventHandler] = []
        self._events: list[WorkOrderEvent] = []

    @property
    def events(self) -> tuple[WorkOrderEvent, ...]:
        """Every event published so far, in publish order."""
        with self._lock:
            return tuple(self._events)

    def subscribe(self, handler: WorkOrderEventHandler) -> Callable[[], None]:
        """Call ``handler`` for each later event; returns a function that unsubscribes it."""
        with self._lock:
            self._handlers.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._handlers:
                    self._handlers.remove(handler)

        return unsubscribe

    def publish(self, event: WorkOrderEvent) -> None:
        with self._lock:
            self._events.append(event)
            handlers = tuple(self._handlers)
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                logger.exception("work-order event handler %r failed for event %s", handler, event.event_id)


__all__ = [
    "PLANNED_CLOSURE_RECORDED",
    "WORK_ORDER_CLOSED",
    "InMemoryWorkOrderEventBus",
    "PlannedClosureRecorded",
    "WorkOrderClosed",
    "WorkOrderClosedLine",
    "WorkOrderEvent",
    "WorkOrderEventHandler",
    "WorkOrderEventPublisher",
]
