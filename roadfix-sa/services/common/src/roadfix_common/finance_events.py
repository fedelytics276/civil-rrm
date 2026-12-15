"""Budget events and the pluggable publisher that carries them (design AP-4).

:class:`BudgetAllocationRecorded` says that a Budget_Allocation of an Authority for a financial
year, or its split across Geographic_Units, was recorded or changed (Requirements 12.1, 12.2).
The dashboard aggregation worker refreshes the Budget_Allocation figures of the Campaign_Metrics
from it (3.8). The event carries identifiers only: consumers read the stored Budget_Allocation
back, so a late or repeated event gives the same result.

Delivery, durability and idempotence follow :mod:`roadfix_common.events`: the Audit_Log entry
named by ``audit_entry_id`` is the durable record, and consumers must be idempotent on
``event_id``. :class:`InMemoryBudgetEventBus` is the in-process default and test double; the
Event_Bus (Kafka, task 17.1) provides another implementation that publishes ``to_message()``
keyed by ``authority_id``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

logger = logging.getLogger(__name__)

BUDGET_ALLOCATION_RECORDED = "finance.budget_allocation_recorded"
"""Event type name of :class:`BudgetAllocationRecorded`; the Event_Bus topic of task 17.1."""


@dataclass(frozen=True, slots=True)
class BudgetAllocationRecorded:
    """A Budget_Allocation (or its split) was recorded, as in Audit_Log entry ``audit_entry_id``."""

    authority_id: str
    financial_year: int
    """Calendar year the financial year starts in."""
    recorded_at: datetime
    recorded_by: str
    audit_entry_id: int
    event_id: UUID = field(default_factory=uuid4)

    def to_message(self) -> dict[str, Any]:
        """JSON-ready payload for the Event_Bus."""
        return {
            "event_type": BUDGET_ALLOCATION_RECORDED,
            "event_id": str(self.event_id),
            "authority_id": self.authority_id,
            "financial_year": self.financial_year,
            "recorded_at": self.recorded_at.isoformat(),
            "recorded_by": self.recorded_by,
            "audit_entry_id": self.audit_entry_id,
        }


BudgetEventHandler = Callable[[BudgetAllocationRecorded], object]


@runtime_checkable
class BudgetEventPublisher(Protocol):
    """Where the Finance_Module sends budget events once they have committed."""

    def publish(self, event: BudgetAllocationRecorded) -> None:
        """Deliver ``event``. Must not raise for a consumer's failure: the change is already saved."""
        ...


class InMemoryBudgetEventBus:
    """In-process :class:`BudgetEventPublisher` with subscribers, for one process and for tests.

    Handlers run synchronously in subscription order. A failing handler is logged and does not
    stop the others or the publishing service.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handlers: list[BudgetEventHandler] = []
        self._events: list[BudgetAllocationRecorded] = []

    @property
    def events(self) -> tuple[BudgetAllocationRecorded, ...]:
        """Every event published so far, in publish order."""
        with self._lock:
            return tuple(self._events)

    def subscribe(self, handler: BudgetEventHandler) -> Callable[[], None]:
        """Call ``handler`` for each later event; returns a function that unsubscribes it."""
        with self._lock:
            self._handlers.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._handlers:
                    self._handlers.remove(handler)

        return unsubscribe

    def publish(self, event: BudgetAllocationRecorded) -> None:
        with self._lock:
            self._events.append(event)
            handlers = tuple(self._handlers)
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                logger.exception("budget event handler %r failed for event %s", handler, event.event_id)


__all__ = [
    "BUDGET_ALLOCATION_RECORDED",
    "BudgetAllocationRecorded",
    "BudgetEventHandler",
    "BudgetEventPublisher",
    "InMemoryBudgetEventBus",
]
