"""Routing_Engine on PostGIS (Requirements 6.2, 6.3, 6.4, 6.5, 6.11, 18.7).

Authorities, Road_Segments and verified Incidents are written directly on the shared
``db_connection`` (rolled back after each test). ``JRA`` and ``GT-ROADS`` save both mandatory
SLA values at :data:`START`; ``SANRAL`` has none, so routing to it is blocked (18.7).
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
from roadfix_common.domain import IncidentStatus, Role, TriageReason
from roadfix_common.events import IncidentStatusChanged, InMemoryStatusChangeBus, StatusChangeCause
from roadfix_routing import (
    IncidentNotInRoutingQueue,
    RoutingInputInvalid,
    RoutingService,
    WarRoomAssignmentRequest,
    create_routing_router,
)
from roadfix_routing.tasks import RoutingTasks

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
MANDATORY = {"acknowledgement_sla_hours": 24, "repair_sla_low_hours": 2_160}
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)
JRA_OFFICER = principal_for("to-JRA", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="JRA")], mfa=True)
JRA_MANAGER = principal_for("rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
POINT = (28.1, -26.2)


def east(point: tuple[float, float], metres: float) -> tuple[float, float]:
    """``point`` moved ``metres`` east (negative: west)."""
    return point[0] + metres / (111_320.0 * math.cos(math.radians(point[1]))), point[1]


# --- Fixtures -----------------------------------------------------------------------------------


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
def config(factory: sessionmaker[Session], access: AccessControl) -> AuthorityConfigService:
    return AuthorityConfigService(factory, access)


@pytest.fixture
def authorities(db_connection: Connection, config: AuthorityConfigService) -> None:
    for authority_id, kind in (("JRA", "metro road agency"), ("GT-ROADS", "provincial roads department"), ("SANRAL", "SANRAL")):
        db_connection.execute(
            text("INSERT INTO authority (id, name, authority_type) VALUES (:id, :id, :kind)"),
            {"id": authority_id, "kind": kind},
        )
    config.save(ADMIN, "JRA", MANDATORY)
    config.save(ADMIN, "GT-ROADS", MANDATORY)


@pytest.fixture
def bus() -> InMemoryStatusChangeBus:
    return InMemoryStatusChangeBus()


@pytest.fixture
def routing(
    factory: sessionmaker[Session], access: AccessControl, bus: InMemoryStatusChangeBus, authorities: None
) -> RoutingService:
    return RoutingService(factory, access, publisher=bus)


def add_segment(connection: Connection, segment_id: str, owner: str, metres_east: float) -> None:
    """A 200 m north-south Road_Segment ``metres_east`` of :data:`POINT`."""
    x, y = east(POINT, metres_east)
    geometry = {"type": "LineString", "coordinates": [[x, y - 0.001], [x, y + 0.001]]}
    connection.execute(
        text(
            "INSERT INTO road_segment (id, owner_authority_id, geometry)"
            " VALUES (:id, :owner, ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326))"
        ),
        {"id": segment_id, "owner": owner, "geometry": json.dumps(geometry)},
    )


def add_verified(
    connection: Connection, point: tuple[float, float] = POINT, *, verified_at: datetime | None = None
) -> UUID:
    """A verified Incident at ``point``, created one hour before verification."""
    verified = verified_at or START + timedelta(hours=1)
    incident_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, created_at, updated_at, verified_at)"
            " VALUES (:id, 'verified', 'High', ST_SetSRID(ST_MakePoint(:x, :y), 4326), :created, :created, :verified)"
        ),
        {"id": incident_id, "x": point[0], "y": point[1], "created": verified - timedelta(hours=1), "verified": verified},
    )
    return incident_id


def verified_event(incident_id: UUID) -> IncidentStatusChanged:
    return IncidentStatusChanged(
        incident_id=incident_id,
        previous_status=IncidentStatus.RECEIVED,
        new_status=IncidentStatus.VERIFIED,
        changed_at=START,
        actor="to-JRA",
        cause=StatusChangeCause.VERIFIED,
        audit_entry_id=1,
    )


def incident(factory: sessionmaker[Session], incident_id: UUID) -> Any:
    with factory() as session:
        return session.execute(
            text(
                "SELECT status, authority_id, road_segment_id, assigned_at, routed_at, config_snapshot"
                " FROM incident WHERE id = :id"
            ),
            {"id": incident_id},
        ).one()


def open_items(factory: sessionmaker[Session], incident_id: UUID) -> dict[str, Any]:
    with factory() as session:
        rows = session.execute(
            text("SELECT reason, detail FROM triage_queue_item WHERE incident_id = :id AND resolved_at IS NULL"),
            {"id": incident_id},
        ).all()
    return {r.reason: r.detail for r in rows}


def assignments(factory: sessionmaker[Session], incident_id: UUID) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT authority_id, method, road_segment_id, distance_m, assigned_by FROM incident_assignment"
                " WHERE incident_id = :id ORDER BY id"
            ),
            {"id": incident_id},
        ).all()


ROUTED_AT = START + timedelta(hours=1, minutes=1)


@pytest.fixture(autouse=True)
def _after_verification(clock: ManualClock, routing: RoutingService) -> None:
    """Routing runs one minute after the Incidents' verification."""
    clock.set(ROUTED_AT)


# --- Automatic routing (6.2) --------------------------------------------------------------------


def test_verified_event_assigns_nearest_owner_within_30_m(
    routing: RoutingService, bus: InMemoryStatusChangeBus, db_connection: Connection, factory: sessionmaker[Session]
):
    add_segment(db_connection, "M1-near", "JRA", 8)
    add_segment(db_connection, "R55-far", "GT-ROADS", -20)
    incident_id = add_verified(db_connection)
    bus.subscribe(routing.handle_status_change)

    bus.publish(verified_event(incident_id))

    row = incident(factory, incident_id)
    assert (row.status, row.authority_id, row.road_segment_id) == ("assigned", "JRA", "M1-near")
    assert row.assigned_at == ROUTED_AT and row.routed_at == ROUTED_AT
    assert (row.config_snapshot["authority_id"], row.config_snapshot["acknowledgement_sla_hours"]) == ("JRA", 24)
    [history] = assignments(factory, incident_id)
    assert (history.authority_id, history.method, history.road_segment_id, history.assigned_by) == (
        "JRA",
        "routing engine",
        "M1-near",
        "routing_engine",
    )
    assert 7.5 < float(history.distance_m) < 8.5
    assert open_items(factory, incident_id) == {}
    with factory() as session:
        entry = session.execute(
            text("SELECT id, actor, previous_value, new_value FROM audit_log WHERE record_id = :id ORDER BY id DESC LIMIT 1"),
            {"id": str(incident_id)},
        ).one()
    assert (entry.actor, entry.previous_value["status"], entry.new_value["status"]) == ("routing_engine", "verified", "assigned")
    assert entry.new_value["authority_id"] == "JRA"
    routed = bus.events[-1]
    assert (routed.new_status, routed.cause, routed.authority_id, routed.audit_entry_id) == (
        IncidentStatus.ASSIGNED,
        StatusChangeCause.ROUTED,
        "JRA",
        entry.id,
    )
    assert routing.route_incident(incident_id) is None  # idempotent
    assert len(assignments(factory, incident_id)) == 1


def test_equidistant_segments_of_different_owners_flag_ambiguous_ownership(
    routing: RoutingService, bus: InMemoryStatusChangeBus, db_connection: Connection, factory: sessionmaker[Session]
):
    add_segment(db_connection, "M1", "JRA", 10)
    add_segment(db_connection, "R55", "GT-ROADS", -10.5)
    incident_id = add_verified(db_connection)

    outcome = routing.route_incident(incident_id)

    assert (outcome.authority_id, outcome.triage_reason) == (None, TriageReason.AMBIGUOUS_OWNERSHIP)
    row = incident(factory, incident_id)
    assert (row.status, row.authority_id, row.routed_at) == ("verified", None, ROUTED_AT)
    detail = open_items(factory, incident_id)["ambiguous ownership"]
    assert {c["road_segment_id"] for c in detail["candidates"]} == {"M1", "R55"}
    assert assignments(factory, incident_id) == []
    assert bus.events == ()


def test_no_segment_within_30_m_flags_no_road_match(
    routing: RoutingService, db_connection: Connection, factory: sessionmaker[Session]
):
    add_segment(db_connection, "M1", "JRA", 31)
    incident_id = add_verified(db_connection)

    outcome = routing.route_incident(incident_id)

    assert outcome.triage_reason is TriageReason.NO_ROAD_MATCH
    assert incident(factory, incident_id).authority_id is None
    assert set(open_items(factory, incident_id)) == {"no road match"}


def test_routing_blocked_authority_goes_to_triage_until_configured(
    routing: RoutingService,
    config: AuthorityConfigService,
    clock: ManualClock,
    db_connection: Connection,
    factory: sessionmaker[Session],
):
    add_segment(db_connection, "N1", "SANRAL", 5)
    incident_id = add_verified(db_connection)

    assert routing.route_pending().queued == 1

    detail = open_items(factory, incident_id)["routing blocked"]
    assert (detail["authority_id"], detail["road_segment_id"]) == ("SANRAL", "N1")
    assert {m["field"] for m in detail["missing"]} == {"acknowledgement_sla_hours", "repair_sla_low_hours"}
    assert incident(factory, incident_id).status == "verified"
    assert routing.route_pending().evaluated == 0  # still blocked: nothing re-evaluated

    clock.advance(timedelta(hours=2))
    config.save(ADMIN, "SANRAL", {"acknowledgement_sla_hours": 48, "repair_sla_low_hours": 4_000})
    result = routing.route_pending()

    assert (result.evaluated, result.assigned) == (1, 1)
    row = incident(factory, incident_id)
    assert (row.status, row.authority_id) == ("assigned", "SANRAL")
    # Created before SANRAL was onboarded: the configuration in force at assignment is copied.
    assert (row.config_snapshot["version"], row.config_snapshot["acknowledgement_sla_hours"]) == (1, 48)
    assert open_items(factory, incident_id) == {}


def test_sweep_routes_verified_incidents_whose_event_was_lost(
    routing: RoutingService, db_connection: Connection, factory: sessionmaker[Session]
):
    add_segment(db_connection, "M1", "JRA", 3)
    first, second = add_verified(db_connection), add_verified(db_connection, east(POINT, 100))

    result = routing.route_pending()

    assert (result.evaluated, result.assigned, result.queued) == (2, 1, 1)
    assert incident(factory, first).authority_id == "JRA"
    assert set(open_items(factory, second)) == {"no road match"}
    assert routing.route_pending().evaluated == 0


# --- War_Room assignment (6.5) ------------------------------------------------------------------


def test_war_room_assigns_from_triage_queue(
    routing: RoutingService, bus: InMemoryStatusChangeBus, db_connection: Connection, factory: sessionmaker[Session]
):
    add_segment(db_connection, "M1", "JRA", 10)
    add_segment(db_connection, "R55", "GT-ROADS", -10.2)
    incident_id = add_verified(db_connection)
    routing.route_incident(incident_id)
    queue = routing.triage_queue(WAR_ROOM)
    assert queue.counts[TriageReason.AMBIGUOUS_OWNERSHIP] == 1
    assert [i.incident_id for i in queue.items] == [incident_id]

    result = routing.assign_from_triage(WAR_ROOM, incident_id, WarRoomAssignmentRequest(authority_id="GT-ROADS"))

    assert (result.status, result.authority_id, result.road_segment_id) == ("assigned", "GT-ROADS", "R55")
    assert result.resolved_reasons == (TriageReason.AMBIGUOUS_OWNERSHIP,)
    row = incident(factory, incident_id)
    assert (row.status, row.authority_id, row.assigned_at) == ("assigned", "GT-ROADS", ROUTED_AT)
    assert row.config_snapshot["authority_id"] == "GT-ROADS"
    assert open_items(factory, incident_id) == {}
    assert [(a.method, a.assigned_by) for a in assignments(factory, incident_id)] == [("war room", "war-room-1")]
    event = bus.events[-1]
    assert (event.cause, event.actor, event.authority_id) == (StatusChangeCause.WAR_ROOM_ASSIGNED, "war-room-1", "GT-ROADS")
    assert routing.triage_queue(WAR_ROOM).items == ()
    with pytest.raises(IncidentNotInRoutingQueue):
        routing.assign_from_triage(WAR_ROOM, incident_id, WarRoomAssignmentRequest(authority_id="JRA"))


def test_war_room_assignment_refusals(
    routing: RoutingService, db_connection: Connection, factory: sessionmaker[Session]
):
    incident_id = add_verified(db_connection)
    with pytest.raises(IncidentNotInRoutingQueue):  # not routed yet, so not in the queue
        routing.assign_from_triage(WAR_ROOM, incident_id, WarRoomAssignmentRequest(authority_id="JRA"))
    routing.route_incident(incident_id)  # no road match
    with pytest.raises(RoutingInputInvalid, match="blocked"):
        routing.assign_from_triage(WAR_ROOM, incident_id, WarRoomAssignmentRequest(authority_id="SANRAL"))
    with pytest.raises(RoutingInputInvalid, match="does not exist"):
        routing.assign_from_triage(WAR_ROOM, incident_id, WarRoomAssignmentRequest(authority_id="NOPE"))
    with pytest.raises(AccessDenied):
        routing.assign_from_triage(JRA_OFFICER, incident_id, WarRoomAssignmentRequest(authority_id="JRA"))
    assert incident(factory, incident_id).status == "verified"
    assert set(open_items(factory, incident_id)) == {"no road match"}


# --- Auto-assignment rate (6.11) ----------------------------------------------------------------


def test_auto_assignment_rate_per_authority_and_national(
    routing: RoutingService, db_connection: Connection
):
    add_segment(db_connection, "M1", "JRA", 4)
    add_verified(db_connection)  # auto-assigned to JRA
    manual = add_verified(db_connection, east(POINT, 500))  # no road match, then War_Room to JRA
    add_verified(db_connection, east(POINT, 1_000))  # no road match, left in the queue
    add_verified(db_connection, verified_at=START - timedelta(days=10))  # outside the range
    routing.route_pending()
    routing.assign_from_triage(WAR_ROOM, manual, WarRoomAssignmentRequest(authority_id="JRA"))
    day = START.date()

    report = routing.auto_assignment_rate(WAR_ROOM, day, day)

    assert (report.national.verified_count, report.national.auto_assigned_count, report.national.rate_pct) == (3, 1, 33.3)
    by_authority = {r.authority_id: r for r in report.authorities}
    assert (by_authority["JRA"].verified_count, by_authority["JRA"].rate_pct) == (2, 50.0)
    assert by_authority["GT-ROADS"].rate_pct is None
    assert routing.auto_assignment_rate(WAR_ROOM, day - timedelta(days=10), day).national.rate_pct == 50.0

    own = routing.auto_assignment_rate(JRA_MANAGER, day, day)
    assert [r.authority_id for r in own.authorities] == ["JRA"]
    with pytest.raises(RoutingInputInvalid):
        routing.auto_assignment_rate(WAR_ROOM, day, day - timedelta(days=1))


# --- Celery wiring and API ----------------------------------------------------------------------


def test_celery_subscriber_routes_on_verified_event(
    routing: RoutingService, db_connection: Connection, factory: sessionmaker[Session]
):
    app = Celery("routing-test")
    app.conf.update(task_always_eager=True)
    tasks = RoutingTasks(app, routing)
    events = InMemoryStatusChangeBus()
    tasks.subscribe(events)
    add_segment(db_connection, "M1", "JRA", 2)
    incident_id = add_verified(db_connection)

    events.publish(verified_event(incident_id))

    assert incident(factory, incident_id).authority_id == "JRA"
    assert "roadfix.routing.route_pending_incidents" in app.conf.beat_schedule
    with pytest.raises(ValueError):
        RoutingTasks(Celery("slow"), routing, pending_sweep_interval=timedelta(minutes=5))


def test_api_status_codes(routing: RoutingService, db_connection: Connection):
    app = FastAPI()
    app.include_router(create_routing_router(routing, current_principal=lambda: WAR_ROOM))
    client = TestClient(app)
    incident_id = add_verified(db_connection)

    assert client.put(f"/incidents/{incident_id}/authority", json={"authority_id": "JRA"}).status_code == 409
    assert client.put(f"/incidents/{uuid4()}/authority", json={"authority_id": "JRA"}).status_code == 404
    routing.route_incident(incident_id)
    queue = client.get("/triage/routing", params={"reason": "no road match"}).json()
    assert queue["counts"] == {"no road match": 1}
    blocked = client.put(f"/incidents/{incident_id}/authority", json={"authority_id": "SANRAL"})
    assert (blocked.status_code, blocked.json()["detail"]["field"]) == (422, "authority_id")
    assigned = client.put(f"/incidents/{incident_id}/authority", json={"authority_id": "JRA"})
    assert (assigned.status_code, assigned.json()["status"]) == (200, "assigned")
    day = START.date().isoformat()
    rate = client.get("/routing/auto-assignment-rate", params={"date_from": day, "date_to": day}).json()
    assert (rate["national"]["verified_count"], rate["national"]["rate_pct"]) == (1, 0.0)
    assert client.get("/triage/routing", params={"reason": "unlocated"}).status_code == 422
