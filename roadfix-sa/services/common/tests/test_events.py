"""Incident status-change events and the in-memory publisher."""

from __future__ import annotations

import json
from datetime import datetime
from uuid import uuid4

from roadfix_common.clock import SAST
from roadfix_common.domain import IncidentStatus, RejectionReason
from roadfix_common.events import (
    INCIDENT_STATUS_CHANGED,
    IncidentStatusChanged,
    InMemoryStatusChangeBus,
    StatusChangeCause,
    StatusChangePublisher,
)


def _event() -> IncidentStatusChanged:
    return IncidentStatusChanged(
        incident_id=uuid4(),
        previous_status=IncidentStatus.RECEIVED,
        new_status=IncidentStatus.REJECTED,
        changed_at=datetime(2026, 6, 1, 9, 0, tzinfo=SAST),
        actor="to-1",
        cause=StatusChangeCause.REJECTED,
        audit_entry_id=7,
        rejection_reason=RejectionReason.PRIVATE_PROPERTY,
    )


def test_bus_delivers_to_every_subscriber_even_when_one_fails():
    bus = InMemoryStatusChangeBus()
    assert isinstance(bus, StatusChangePublisher)
    received: list[IncidentStatusChanged] = []

    def broken(_: IncidentStatusChanged) -> None:
        raise RuntimeError("consumer down")

    bus.subscribe(broken)
    unsubscribe = bus.subscribe(received.append)
    first, second = _event(), _event()

    bus.publish(first)
    unsubscribe()
    bus.publish(second)

    assert received == [first]
    assert bus.events == (first, second)


def test_message_is_json_ready():
    event = _event()
    message = json.loads(json.dumps(event.to_message()))
    assert message["event_type"] == INCIDENT_STATUS_CHANGED
    assert message["incident_id"] == str(event.incident_id)
    assert (message["previous_status"], message["new_status"]) == ("received", "rejected")
    assert message["rejection_reason"] == "private property"
    assert message["changed_at"] == "2026-06-01T09:00:00+02:00"
    assert message["severity"] is None and message["surviving_incident_id"] is None
