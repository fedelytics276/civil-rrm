"""Ownership disputes (Requirements 6.6, 6.7, 6.8, 6.9).

The validation rules are checked on :func:`dispute_violations` alone; the rest runs on PostGIS
with Authorities, a Road_Segment and a verified Incident written directly on the shared
``db_connection`` (rolled back after each test). The Incident is routed to ``JRA`` (owner of
``M1``) before each test. ``JRA`` and ``GT-ROADS`` have both mandatory SLA values; ``SANRAL``
has none, so assignment to it is blocked (18.7).
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from celery import Celery
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.config import AuthorityConfigService
from roadfix_common.domain import (
    DisputeNotificationRecipient,
    IncidentStatus,
    OwnershipDisputeResolution,
    OwnershipDisputeStatus,
    Role,
)
from roadfix_common.events import InMemoryStatusChangeBus, StatusChangeCause
from roadfix_routing import (
    DisputeAlreadyResolved,
    DisputeNotification,
    DisputeRejected,
    DisputeResolutionRequest,
    DisputeService,
    DisputeViolationCode,
    InMemoryDisputeNotifier,
    OwnershipDisputeRequest,
    RoutingService,
    create_dispute_router,
    dispute_violations,
)
from roadfix_routing.tasks import DELIVER_DISPUTE_NOTIFICATIONS_TASK, DisputeTasks

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
MANDATORY = {"acknowledgement_sla_hours": 24, "repair_sla_low_hours": 2_160}
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)
JRA_OFFICER = principal_for("to-JRA", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="JRA")], mfa=True)
GT_OFFICER = principal_for("to-GT", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="GT-ROADS")], mfa=True)
POINT = (28.1, -26.2)
REASON = "Segment is a provincial road (R55) per the 2024 gazette"
DISPUTE = OwnershipDisputeRequest(proposed_authority_id="GT-ROADS", reason=REASON)

Code = DisputeViolationCode
Recipient = DisputeNotificationRecipient


# --- Validation rules (6.7) ---------------------------------------------------------------------


def _codes(request: OwnershipDisputeRequest, *, open_dispute: bool = False) -> list[DisputeViolationCode]:
    violations = dispute_violations(
        request, current_authority_id="JRA", registered_authorities={"JRA", "GT-ROADS"}, has_open_dispute=open_dispute
    )
    return [v.code for v in violations]


def test_valid_dispute_has_no_violations() -> None:
    assert _codes(DISPUTE) == []
    assert _codes(OwnershipDisputeRequest(proposed_authority_id="GT-ROADS", reason="x" * 500)) == []


@pytest.mark.parametrize(
    ("request_fields", "open_dispute", "expected"),
    [
        ({"reason": REASON}, False, [Code.MISSING_PROPOSED_AUTHORITY]),
        ({"proposed_authority_id": "JRA", "reason": REASON}, False, [Code.PROPOSED_IS_CURRENT]),
        ({"proposed_authority_id": "NOPE", "reason": REASON}, False, [Code.UNKNOWN_AUTHORITY]),
        ({"proposed_authority_id": "GT-ROADS"}, False, [Code.MISSING_REASON]),
        ({"proposed_authority_id": "GT-ROADS", "reason": "   "}, False, [Code.MISSING_REASON]),
        ({"proposed_authority_id": "GT-ROADS", "reason": "x" * 501}, False, [Code.REASON_TOO_LONG]),
        ({"proposed_authority_id": "GT-ROADS", "reason": REASON}, True, [Code.DISPUTE_ALREADY_OPEN]),
        ({}, True, [Code.MISSING_PROPOSED_AUTHORITY, Code.MISSING_REASON, Code.DISPUTE_ALREADY_OPEN]),
    ],
)
def test_each_failing_condition_is_identified(
    request_fields: dict[str, str], open_dispute: bool, expected: list[DisputeViolationCode]
) -> None:
    assert _codes(OwnershipDisputeRequest(**request_fields), open_dispute=open_dispute) == expected


# --- Fixtures -----------------------------------------------------------------------------------


class FlakyNotifier(InMemoryDisputeNotifier):
    """Refuses the first ``failures`` notifications."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    def notify(self, notification: DisputeNotification) -> None:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("notification gateway unavailable")
        super().notify(notification)


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def access(factory: sessionmaker[Session], clock: ManualClock) -> AccessControl:
    return AccessControl(factory, AuditLog(clock))


@pytest.fixture
def bus() -> InMemoryStatusChangeBus:
    return InMemoryStatusChangeBus()


@pytest.fixture
def notifier() -> InMemoryDisputeNotifier:
    return InMemoryDisputeNotifier()


@pytest.fixture
def routing(factory: sessionmaker[Session], access: AccessControl, bus: InMemoryStatusChangeBus) -> RoutingService:
    return RoutingService(factory, access, publisher=bus)


@pytest.fixture
def disputes(
    factory: sessionmaker[Session], access: AccessControl, bus: InMemoryStatusChangeBus, notifier: InMemoryDisputeNotifier
) -> DisputeService:
    return DisputeService(factory, access, notifier=notifier, publisher=bus)


@pytest.fixture
def incident_id(
    db_connection: Connection, access: AccessControl, factory: sessionmaker[Session], routing: RoutingService, clock: ManualClock
) -> UUID:
    """A verified Incident 5 m from ``M1`` (owned by JRA), routed to JRA at :data:`START` + 1 h."""
    for authority_id, kind in (("JRA", "metro road agency"), ("GT-ROADS", "provincial roads department"), ("SANRAL", "SANRAL")):
        db_connection.execute(
            text("INSERT INTO authority (id, name, authority_type) VALUES (:id, :id, :kind)"),
            {"id": authority_id, "kind": kind},
        )
    config = AuthorityConfigService(factory, access)
    config.save(ADMIN, "JRA", MANDATORY)
    config.save(ADMIN, "GT-ROADS", {"acknowledgement_sla_hours": 48, "repair_sla_low_hours": 1_000})
    x = POINT[0] + 5 / (111_320.0 * math.cos(math.radians(POINT[1])))
    geometry = {"type": "LineString", "coordinates": [[x, POINT[1] - 0.001], [x, POINT[1] + 0.001]]}
    db_connection.execute(
        text(
            "INSERT INTO road_segment (id, owner_authority_id, geometry)"
            " VALUES ('M1', 'JRA', ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326))"
        ),
        {"geometry": json.dumps(geometry)},
    )
    new_id = uuid4()
    db_connection.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, created_at, updated_at, verified_at)"
            " VALUES (:id, 'verified', 'High', ST_SetSRID(ST_MakePoint(:x, :y), 4326), :created, :created, :verified)"
        ),
        {"id": new_id, "x": POINT[0], "y": POINT[1], "created": START, "verified": START + timedelta(minutes=50)},
    )
    clock.set(START + timedelta(hours=1))
    assert routing.route_incident(new_id).authority_id == "JRA"
    clock.set(START + timedelta(days=1))
    return new_id


DISPUTED_AT = START + timedelta(days=1)


def incident(factory: sessionmaker[Session], incident_id: UUID) -> Any:
    with factory() as session:
        return session.execute(
            text("SELECT status, authority_id, road_segment_id, assigned_at, verified_at, config_snapshot FROM incident WHERE id = :id"),
            {"id": incident_id},
        ).one()


def segment_owner(factory: sessionmaker[Session]) -> str:
    with factory() as session:
        return session.execute(text("SELECT owner_authority_id FROM road_segment WHERE id = 'M1'")).scalar_one()


def audit_entries(factory: sessionmaker[Session], record_type: str, record_id: Any) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT id, actor, action_type, previous_value, new_value FROM audit_log"
                " WHERE record_type = :type AND record_id = :id ORDER BY id"
            ),
            {"type": record_type, "id": str(record_id)},
        ).all()


def dispute_count(factory: sessionmaker[Session], incident_id: UUID) -> int:
    with factory() as session:
        return session.execute(
            text("SELECT count(*) FROM ownership_dispute WHERE incident_id = :id"), {"id": incident_id}
        ).scalar_one()


# --- Raising a dispute (6.6, 6.7) ---------------------------------------------------------------


def test_dispute_is_recorded_kept_assigned_and_war_room_notified(
    disputes: DisputeService, notifier: InMemoryDisputeNotifier, factory: sessionmaker[Session], incident_id: UUID
):
    dispute = disputes.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    assert (dispute.disputed_by, dispute.disputing_authority_id, dispute.proposed_authority_id) == ("to-JRA", "JRA", "GT-ROADS")
    assert (dispute.reason, dispute.created_at, dispute.status) == (REASON, DISPUTED_AT, OwnershipDisputeStatus.OPEN)
    assert dispute.road_segment_id == "M1"
    row = incident(factory, incident_id)
    assert (row.status, row.authority_id) == ("assigned", "JRA")

    [sent] = notifier.notifications
    assert (sent.recipient, sent.authority_id, sent.dispute_id, sent.incident_id) == (
        Recipient.WAR_ROOM,
        None,
        dispute.id,
        incident_id,
    )
    [entry] = audit_entries(factory, "ownership_dispute", dispute.id)
    assert (entry.actor, entry.action_type, entry.previous_value) == ("to-JRA", "create", None)
    assert entry.new_value["proposed_authority_id"] == "GT-ROADS" and entry.new_value["reason"] == REASON

    queue = disputes.open_disputes(WAR_ROOM)
    assert queue.open_count == 1
    [item] = queue.items
    assert (item.dispute.id, item.incident_status, item.war_room_notified_at) == (
        dispute.id,
        IncidentStatus.ASSIGNED,
        DISPUTED_AT,
    )


def test_invalid_or_unauthorised_disputes_change_nothing(
    disputes: DisputeService, factory: sessionmaker[Session], incident_id: UUID
):
    with pytest.raises(DisputeRejected) as same:
        disputes.create_dispute(JRA_OFFICER, incident_id, OwnershipDisputeRequest(proposed_authority_id="JRA", reason=REASON))
    assert [v.code for v in same.value.violations] == [Code.PROPOSED_IS_CURRENT]
    with pytest.raises(DisputeRejected, match="reason"):
        disputes.create_dispute(JRA_OFFICER, incident_id, OwnershipDisputeRequest(proposed_authority_id="GT-ROADS"))
    with pytest.raises(AccessDenied):  # another Authority's Triage_Officer
        disputes.create_dispute(GT_OFFICER, incident_id, DISPUTE)
    with pytest.raises(AccessDenied):  # War_Room_Operators resolve, they do not dispute
        disputes.create_dispute(WAR_ROOM, incident_id, DISPUTE)
    assert dispute_count(factory, incident_id) == 0

    disputes.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    with pytest.raises(DisputeRejected) as twice:
        disputes.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    assert [v.code for v in twice.value.violations] == [Code.DISPUTE_ALREADY_OPEN]
    assert dispute_count(factory, incident_id) == 1
    assert incident(factory, incident_id).authority_id == "JRA"


def test_failed_war_room_notification_is_delivered_by_the_sweep(
    factory: sessionmaker[Session], access: AccessControl, clock: ManualClock, incident_id: UUID
):
    notifier = FlakyNotifier(failures=1)
    service = DisputeService(factory, access, notifier=notifier)
    dispute = service.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    assert notifier.notifications == []
    assert service.open_disputes(WAR_ROOM).items[0].war_room_notified_at is None

    clock.advance(timedelta(minutes=1))
    result = service.deliver_notifications()
    assert (result.delivered, result.failed, result.overdue_war_room) == (1, 0, 0)
    assert [n.dispute_id for n in notifier.notifications] == [dispute.id]
    assert service.open_disputes(WAR_ROOM).items[0].war_room_notified_at == DISPUTED_AT + timedelta(minutes=1)
    assert service.deliver_notifications().delivered == 0  # delivered once
    with factory() as session:
        attempts = session.execute(text("SELECT attempts, last_error FROM ownership_dispute_notification")).one()
    assert attempts.attempts == 2 and attempts.last_error is None


def test_overdue_war_room_notification_is_reported(
    factory: sessionmaker[Session], access: AccessControl, clock: ManualClock, incident_id: UUID
):
    service = DisputeService(factory, access, notifier=FlakyNotifier(failures=99))
    service.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    clock.advance(timedelta(minutes=16))
    result = service.deliver_notifications()
    assert (result.delivered, result.failed, result.overdue_war_room) == (0, 1, 1)


# --- Resolving (6.8, 6.9) -----------------------------------------------------------------------


def test_reassignment_moves_incident_and_road_ownership_with_separate_audit_entries(
    disputes: DisputeService,
    routing: RoutingService,
    notifier: InMemoryDisputeNotifier,
    bus: InMemoryStatusChangeBus,
    clock: ManualClock,
    factory: sessionmaker[Session],
    incident_id: UUID,
):
    dispute = disputes.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    resolved_at = DISPUTED_AT + timedelta(hours=3)
    clock.set(resolved_at)
    result = disputes.resolve_dispute(
        WAR_ROOM, dispute.id, DisputeResolutionRequest(resolution=OwnershipDisputeResolution.REASSIGNED)
    )
    assert (result.incident_authority_id, result.road_ownership_map_updated) == ("GT-ROADS", True)
    assert (result.dispute.status, result.dispute.resolution, result.dispute.resolved_by) == (
        OwnershipDisputeStatus.RESOLVED,
        OwnershipDisputeResolution.REASSIGNED,
        "war-room-1",
    )

    row = incident(factory, incident_id)
    assert (row.status, row.authority_id, row.road_segment_id) == ("assigned", "GT-ROADS", "M1")
    assert row.assigned_at == resolved_at  # acknowledgement SLA restarts
    assert row.verified_at == START + timedelta(minutes=50)  # repair SLA start kept
    assert (row.config_snapshot["authority_id"], row.config_snapshot["acknowledgement_sla_hours"]) == ("GT-ROADS", 48)
    assert segment_owner(factory) == "GT-ROADS"
    with factory() as session:
        history = session.execute(
            text("SELECT authority_id, previous_authority_id, method FROM incident_assignment WHERE incident_id = :id ORDER BY id"),
            {"id": incident_id},
        ).all()
    assert [tuple(h) for h in history] == [("JRA", None, "routing engine"), ("GT-ROADS", "JRA", "ownership dispute")]

    *_, reassignment = audit_entries(factory, "incident", incident_id)
    assert (reassignment.previous_value["authority_id"], reassignment.new_value["authority_id"]) == ("JRA", "GT-ROADS")
    [ownership] = audit_entries(factory, "road_segment", "M1")
    assert (ownership.previous_value, ownership.new_value["owner_authority_id"]) == ({"owner_authority_id": "JRA"}, "GT-ROADS")
    _, resolution = audit_entries(factory, "ownership_dispute", dispute.id)
    assert resolution.new_value["resolution"] == "reassigned"
    assert reassignment.id < ownership.id < resolution.id

    assert {(n.recipient, n.authority_id) for n in notifier.notifications[1:]} == {
        (Recipient.PREVIOUS_AUTHORITY, "JRA"),
        (Recipient.NEW_AUTHORITY, "GT-ROADS"),
    }
    event = bus.events[-1]
    assert (event.cause, event.authority_id, event.audit_entry_id) == (
        StatusChangeCause.OWNERSHIP_DISPUTE_REASSIGNED,
        "GT-ROADS",
        reassignment.id,
    )
    assert disputes.open_disputes(WAR_ROOM).open_count == 0
    day = (START + timedelta(hours=1)).date()
    assert routing.auto_assignment_rate(WAR_ROOM, day, day).national.auto_assigned_count == 0
    with pytest.raises(DisputeAlreadyResolved):
        disputes.resolve_dispute(WAR_ROOM, dispute.id, DisputeResolutionRequest(resolution=OwnershipDisputeResolution.CONFIRMED))


def test_reassignment_to_unusable_authority_changes_nothing(
    disputes: DisputeService, factory: sessionmaker[Session], incident_id: UUID
):
    dispute = disputes.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    reassign = OwnershipDisputeResolution.REASSIGNED
    for authority_id, code in (("SANRAL", Code.AUTHORITY_ROUTING_BLOCKED), ("JRA", Code.PROPOSED_IS_CURRENT), ("NOPE", Code.UNKNOWN_AUTHORITY)):
        with pytest.raises(DisputeRejected) as refused:
            disputes.resolve_dispute(WAR_ROOM, dispute.id, DisputeResolutionRequest(resolution=reassign, authority_id=authority_id))
        assert [v.code for v in refused.value.violations] == [code]
    with pytest.raises(AccessDenied):
        disputes.resolve_dispute(JRA_OFFICER, dispute.id, DisputeResolutionRequest(resolution=reassign))
    assert incident(factory, incident_id).authority_id == "JRA"
    assert segment_owner(factory) == "JRA"
    assert disputes.open_disputes(WAR_ROOM).open_count == 1


def test_confirmation_keeps_assignment_and_map_and_notifies_disputing_authority(
    disputes: DisputeService,
    notifier: InMemoryDisputeNotifier,
    bus: InMemoryStatusChangeBus,
    factory: sessionmaker[Session],
    incident_id: UUID,
):
    dispute = disputes.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    events_before = len(bus.events)
    confirm = OwnershipDisputeResolution.CONFIRMED
    with pytest.raises(DisputeRejected):
        disputes.resolve_dispute(WAR_ROOM, dispute.id, DisputeResolutionRequest(resolution=confirm, authority_id="GT-ROADS"))
    result = disputes.resolve_dispute(WAR_ROOM, dispute.id, DisputeResolutionRequest(resolution=confirm))
    assert (result.dispute.resolution, result.incident_authority_id, result.road_ownership_map_updated) == (
        OwnershipDisputeResolution.CONFIRMED,
        "JRA",
        False,
    )
    row = incident(factory, incident_id)
    assert (row.authority_id, row.assigned_at) == ("JRA", START + timedelta(hours=1))
    assert segment_owner(factory) == "JRA"
    assert audit_entries(factory, "road_segment", "M1") == []
    _, resolution = audit_entries(factory, "ownership_dispute", dispute.id)
    assert (resolution.previous_value, resolution.new_value["resolution"]) == ({"status": "open"}, "confirmed")
    assert (notifier.notifications[-1].recipient, notifier.notifications[-1].authority_id) == (Recipient.DISPUTING_AUTHORITY, "JRA")
    assert len(bus.events) == events_before
    # The dispute is closed, so the Incident can be disputed again.
    assert disputes.create_dispute(JRA_OFFICER, incident_id, DISPUTE).status is OwnershipDisputeStatus.OPEN


# --- Celery wiring and API ----------------------------------------------------------------------


def test_celery_sweep_delivers_pending_notifications(
    factory: sessionmaker[Session], access: AccessControl, incident_id: UUID
):
    notifier = FlakyNotifier(failures=1)
    service = DisputeService(factory, access, notifier=notifier)
    app = Celery("dispute-test")
    app.conf.update(task_always_eager=True)
    tasks = DisputeTasks(app, service)
    assert DELIVER_DISPUTE_NOTIFICATIONS_TASK in app.conf.beat_schedule
    service.create_dispute(JRA_OFFICER, incident_id, DISPUTE)
    assert tasks.deliver_notifications.apply().get()["delivered"] == 1
    with pytest.raises(ValueError):
        DisputeTasks(Celery("slow"), service, sweep_interval=timedelta(minutes=15))


def test_api_status_codes(disputes: DisputeService, incident_id: UUID):
    principal = {"current": JRA_OFFICER}
    app = FastAPI()
    app.include_router(create_dispute_router(disputes, current_principal=lambda: principal["current"]))
    client = TestClient(app)
    invalid = client.post(f"/incidents/{incident_id}/ownership-disputes", json={"proposed_authority_id": "JRA"})
    assert invalid.status_code == 422
    assert [v["code"] for v in invalid.json()["detail"]["violations"]] == ["proposed_is_current", "missing_reason"]
    assert client.post(f"/incidents/{uuid4()}/ownership-disputes", json={}).status_code == 404
    created = client.post(
        f"/incidents/{incident_id}/ownership-disputes", json={"proposed_authority_id": "GT-ROADS", "reason": REASON}
    )
    assert (created.status_code, created.json()["status"]) == (201, "open")
    dispute_id = created.json()["id"]

    principal["current"] = WAR_ROOM
    queue = client.get("/triage/ownership-disputes").json()
    assert (queue["open_count"], queue["items"][0]["dispute"]["id"]) == (1, dispute_id)
    assert client.post(f"/ownership-disputes/{uuid4()}/resolution", json={"resolution": "confirmed"}).status_code == 404
    blocked = client.post(f"/ownership-disputes/{dispute_id}/resolution", json={"resolution": "reassigned", "authority_id": "SANRAL"})
    assert blocked.status_code == 422
    resolved = client.post(f"/ownership-disputes/{dispute_id}/resolution", json={"resolution": "reassigned"})
    assert (resolved.status_code, resolved.json()["incident_authority_id"]) == (200, "GT-ROADS")
    again = client.post(f"/ownership-disputes/{dispute_id}/resolution", json={"resolution": "confirmed"})
    assert again.status_code == 409
