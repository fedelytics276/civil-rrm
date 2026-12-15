"""Event_Bus consumer of the dashboard aggregation worker (design AP-4, Requirement 3.14).

The worker consumes three event types:

* ``incident.status_changed`` (:mod:`roadfix_common.events`): refresh the Incident;
* ``work_order.closed`` (:mod:`roadfix_common.work_order_events`): refresh the repaired Incidents;
* ``finance.budget_allocation_recorded`` (:mod:`roadfix_common.finance_events`): refresh the
  Authority's Budget_Allocation figures.

Until the Event_Bus exists (task 17.1) services publish to in-process buses;
:meth:`DashboardEventConsumer.subscribe` attaches the worker to them. On the Event_Bus,
:meth:`DashboardEventConsumer.run` polls a Kafka consumer subscribed to :data:`TOPICS`. The
consumer is any object with confluent-kafka's ``poll``/``commit`` shape (:class:`KafkaConsumer`),
so the loop is tested without a broker; :func:`create_kafka_consumer` builds a real one.

Events only make the refresh faster. Every change they describe is also recorded in the
``dashboard_pending_incident`` queue by database triggers (or, for budgets, re-read by the Beat
sweep), so a message is committed after it is handled even when handling failed or the payload
was malformed: the sweep picks the change up within one interval, and a poison message never
blocks the partition.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from roadfix_common.events import INCIDENT_STATUS_CHANGED, InMemoryStatusChangeBus
from roadfix_common.finance_events import BUDGET_ALLOCATION_RECORDED, InMemoryBudgetEventBus
from roadfix_common.work_order_events import WORK_ORDER_CLOSED, InMemoryWorkOrderEventBus

from roadfix_dashboard_aggregation.service import DashboardAggregationService

logger = logging.getLogger(__name__)

TOPICS: tuple[str, ...] = (INCIDENT_STATUS_CHANGED, WORK_ORDER_CLOSED, BUDGET_ALLOCATION_RECORDED)
CONSUMER_GROUP = "roadfix-dashboard-aggregation"
BOOTSTRAP_SERVERS_ENV = "ROADFIX_KAFKA_BOOTSTRAP_SERVERS"


class KafkaMessage(Protocol):
    def value(self) -> bytes | str | None: ...

    def error(self) -> object | None: ...


class KafkaConsumer(Protocol):
    """The part of ``confluent_kafka.Consumer`` the loop uses."""

    def poll(self, timeout: float) -> KafkaMessage | None: ...

    def commit(self, message: KafkaMessage, asynchronous: bool) -> object: ...


class MessageOutcome(StrEnum):
    HANDLED = "handled"
    IGNORED = "ignored"
    """Not an event type the worker consumes."""
    MALFORMED = "malformed"
    FAILED = "failed"
    """Handling raised; the pending-queue sweep covers the change."""


@dataclass(frozen=True, slots=True)
class ConsumeResult:
    polled: int
    handled: int
    ignored: int
    malformed: int
    failed: int
    errors: int
    """Broker errors reported on messages."""


def _incident_ids(payload: Mapping[str, Any]) -> list[UUID]:
    ids = [UUID(str(payload["incident_id"]))]
    surviving = payload.get("surviving_incident_id")
    if surviving:
        ids.append(UUID(str(surviving)))
    return ids


class DashboardEventConsumer:
    """Feeds Event_Bus messages and in-process events to a :class:`DashboardAggregationService`."""

    def __init__(self, service: DashboardAggregationService) -> None:
        self.service = service

    def handle_message(self, payload: Mapping[str, Any]) -> MessageOutcome:
        """Handle one decoded ``to_message()`` payload."""
        event_type = payload.get("event_type") if isinstance(payload, Mapping) else None
        incident_ids: list[UUID] | None = None
        authority_id: str | None = None
        try:
            if event_type == INCIDENT_STATUS_CHANGED:
                incident_ids = _incident_ids(payload)
            elif event_type == WORK_ORDER_CLOSED:
                incident_ids = [UUID(str(line["incident_id"])) for line in payload["lines"]]
            elif event_type == BUDGET_ALLOCATION_RECORDED:
                authority_id = payload["authority_id"]
                if not isinstance(authority_id, str) or not authority_id:
                    raise ValueError("authority_id must be a non-empty string")
            else:
                return MessageOutcome.IGNORED
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("malformed %s message ignored: %s", event_type, exc)
            return MessageOutcome.MALFORMED
        try:
            if incident_ids is not None:
                self.service.refresh_incidents(incident_ids)
            else:
                self.service.refresh_budgets(authority_id)
        except Exception:
            logger.exception("handling of a %s message failed; the pending-queue sweep covers it", event_type)
            return MessageOutcome.FAILED
        return MessageOutcome.HANDLED

    def handle_raw(self, raw: bytes | str | None) -> MessageOutcome:
        """Decode a JSON message body and handle it."""
        try:
            payload = json.loads(raw) if raw is not None else None
        except (TypeError, ValueError) as exc:
            logger.warning("undecodable message ignored: %s", exc)
            return MessageOutcome.MALFORMED
        if not isinstance(payload, Mapping):
            return MessageOutcome.MALFORMED
        return self.handle_message(payload)

    def run(
        self,
        consumer: KafkaConsumer,
        *,
        stop: Callable[[], bool] = lambda: False,
        max_messages: int | None = None,
        poll_timeout: float = 1.0,
    ) -> ConsumeResult:
        """Poll ``consumer`` until ``stop()`` is true or ``max_messages`` were polled, committing each
        message after it is handled (at-least-once)."""
        counts = dict.fromkeys(MessageOutcome, 0)
        polled = errors = 0
        while not stop() and (max_messages is None or polled < max_messages):
            message = consumer.poll(poll_timeout)
            if message is None:
                if max_messages is not None:
                    break
                continue
            polled += 1
            if message.error() is not None:
                logger.warning("Event_Bus error: %s", message.error())
                errors += 1
                continue
            counts[self.handle_raw(message.value())] += 1
            consumer.commit(message=message, asynchronous=False)
        return ConsumeResult(
            polled=polled,
            handled=counts[MessageOutcome.HANDLED],
            ignored=counts[MessageOutcome.IGNORED],
            malformed=counts[MessageOutcome.MALFORMED],
            failed=counts[MessageOutcome.FAILED],
            errors=errors,
        )

    def subscribe(
        self,
        status_bus: InMemoryStatusChangeBus | None = None,
        work_order_bus: InMemoryWorkOrderEventBus | None = None,
        budget_bus: InMemoryBudgetEventBus | None = None,
    ) -> Callable[[], None]:
        """Attach the worker to in-process buses; returns a function that detaches it."""
        unsubscribers: list[Callable[[], None]] = []
        if status_bus is not None:
            unsubscribers.append(status_bus.subscribe(self.service.on_status_changed))
        if work_order_bus is not None:
            unsubscribers.append(work_order_bus.subscribe(self.service.on_work_order_event))
        if budget_bus is not None:
            unsubscribers.append(budget_bus.subscribe(self.service.on_budget_recorded))

        def unsubscribe() -> None:
            for undo in unsubscribers:
                undo()

        return unsubscribe


def create_kafka_consumer(env: Mapping[str, str] | None = None) -> Any:
    """A ``confluent_kafka.Consumer`` in group :data:`CONSUMER_GROUP` subscribed to :data:`TOPICS`,
    with offsets committed by :meth:`DashboardEventConsumer.run` only."""
    environ = os.environ if env is None else env
    servers = environ.get(BOOTSTRAP_SERVERS_ENV)
    if not servers:
        raise RuntimeError(f"{BOOTSTRAP_SERVERS_ENV} is not set")
    try:
        from confluent_kafka import Consumer  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on the deployment image
        raise RuntimeError("confluent-kafka is required to consume from the Event_Bus") from exc
    consumer = Consumer(
        {
            "bootstrap.servers": servers,
            "group.id": CONSUMER_GROUP,
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
        }
    )
    consumer.subscribe(list(TOPICS))
    return consumer


__all__ = [
    "BOOTSTRAP_SERVERS_ENV",
    "CONSUMER_GROUP",
    "TOPICS",
    "ConsumeResult",
    "DashboardEventConsumer",
    "KafkaConsumer",
    "KafkaMessage",
    "MessageOutcome",
    "create_kafka_consumer",
]
