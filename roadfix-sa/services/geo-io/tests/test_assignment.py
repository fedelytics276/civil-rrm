"""Incident geographic assignment job, War_Room manual assignment and re-assignment
(Requirements 1.4, 1.5, 1.7, 1.8).

Database tests load a small boundary set through ``GeoExchangeService`` on the shared PostGIS
fixture, with the Celery app in eager mode so tasks run in-process without a broker.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from celery import Celery
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, Role, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain import SettlementArea
from roadfix_db.seed import load_geographic_seed
from roadfix_geo_io.assignment import (
    ASSIGNMENT_ACTOR,
    GeographicAssignment,
    GeographicAssignmentService,
    MunicipalityMatch,
    UnlocatedCause,
    current_boundary_version,
    decide_assignment,
)
from roadfix_geo_io.assignment.api import create_assignment_router
from roadfix_geo_io.assignment.tasks import (
    ASSIGN_PENDING_TASK,
    REASSIGN_OPEN_TASK,
    AssignmentTasks,
)
from roadfix_geo_io.importer import GeoExchangeService

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)
TRIAGE = principal_for("to-jra", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="JRA")], mfa=True)
PRINCIPALS = {p.subject: p for p in (ADMIN, WAR_ROOM, TRIAGE)}


def box(x0: float, y0: float, x1: float, y1: float) -> dict[str, Any]:
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


JHB = box(28.0, -26.3, 28.2, -26.1)
JHB_URBAN = box(28.05, -26.25, 28.15, -26.15)
TSH_OVERLAPPING = box(28.15, -26.3, 28.35, -26.1)
TSH = box(28.2, -26.3, 28.35, -26.1)
DISTRICT = box(28.4, -26.3, 28.8, -26.1)
LOCAL = box(28.4, -26.3, 28.6, -26.1)

P_URBAN = (28.1, -26.2)  # inside JHB's urban boundary
P_RURAL = (28.02, -26.28)  # inside JHB, outside its urban boundary
P_OVERLAP = (28.17, -26.2)  # inside JHB and the overlapping TSH
P_LOCAL = (28.5, -26.2)  # inside the Local Municipality and its District
P_OUTSIDE = (30.0, -29.0)  # outside every boundary


def feature(unit_id: str, geometry: dict[str, Any], **props: Any) -> dict[str, Any]:
    return {"type": "Feature", "id": unit_id, "geometry": geometry, "properties": props}


def host(unit_id: str, kind: str, geometry: dict[str, Any], urban: dict[str, Any] | None = None, **props: Any) -> list[dict[str, Any]]:
    """A Metro or Local Municipality with its Urban and Rural Settlement_Areas."""
    extra = {"urban_boundary": urban} if urban is not None else {}
    features = [feature(unit_id, geometry, name=unit_id, level="Municipality", parent_id="GT", municipality_type=kind, **extra, **props)]
    features += [
        feature(f"{unit_id}-{a[0]}", geometry, name=f"{unit_id} {a}", level="Settlement_Area", parent_id=unit_id, settlement_area=a)
        for a in ("Urban", "Rural")
    ]
    return features


def boundaries(*, jhb_urban: dict[str, Any], tsh: dict[str, Any]) -> str:
    features = [
        *host("JHB", "Metro", JHB, jhb_urban),
        *host("TSH", "Metro", tsh),
        feature("DC42", DISTRICT, name="DC42", level="Municipality", parent_id="GT", municipality_type="District"),
        *host("GT421", "Local", LOCAL, district_id="DC42"),
    ]
    return json.dumps({"type": "FeatureCollection", "features": features})


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    load_geographic_seed(db_connection)
    db_connection.execute(
        text("INSERT INTO authority (id, name, authority_type) VALUES ('JRA', 'Johannesburg Roads Agency', 'metro road agency')")
    )
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def access(factory: sessionmaker[Session], clock: ManualClock) -> AccessControl:
    return AccessControl(factory, AuditLog(clock))


@pytest.fixture
def service(factory: sessionmaker[Session], access: AccessControl) -> GeographicAssignmentService:
    return GeographicAssignmentService(factory, access, batch_size=2)  # small batches exercise the sweep loop


@pytest.fixture
def tasks(service: GeographicAssignmentService) -> AssignmentTasks:
    app = Celery("roadfix-test", set_as_current=False)
    app.conf.update(task_always_eager=True, task_eager_propagates=True)
    return AssignmentTasks(app, service)


@pytest.fixture
def geo(factory: sessionmaker[Session], access: AccessControl, tasks: AssignmentTasks) -> GeoExchangeService:
    exchange = GeoExchangeService(factory, access, on_boundaries_loaded=tasks.on_boundaries_loaded)
    exchange.import_geojson(ADMIN, boundaries(jhb_urban=JHB_URBAN, tsh=TSH_OVERLAPPING))
    return exchange


def add_incident(factory: sessionmaker[Session], point: tuple[float, float], status: str = "received") -> UUID:
    with factory() as session, session.begin():
        return session.execute(
            text(
                "INSERT INTO incident (location, status) VALUES (ST_SetSRID(ST_MakePoint(:x, :y), 4326), :status)"
                " RETURNING id"
            ),
            {"x": point[0], "y": point[1], "status": status},
        ).scalar_one()


def stored(factory: sessionmaker[Session], incident_id: UUID) -> tuple[Any, ...]:
    with factory() as session:
        row = session.execute(
            text(
                "SELECT province_id, municipality_id, settlement_area_id, is_unlocated, geo_boundary_version"
                " FROM incident WHERE id = :id"
            ),
            {"id": incident_id},
        ).one()
    return tuple(row)


def incident_entries(factory: sessionmaker[Session], incident_id: UUID) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT actor, action_type, previous_value, new_value, occurred_at FROM audit_log"
                " WHERE record_type = 'incident' AND record_id = :id ORDER BY id"
            ),
            {"id": str(incident_id)},
        ).all()


def open_triage(factory: sessionmaker[Session], incident_id: UUID) -> list[Any]:
    with factory() as session:
        return session.execute(
            text("SELECT reason, detail FROM triage_queue_item WHERE incident_id = :id AND resolved_at IS NULL"),
            {"id": incident_id},
        ).all()


def version(factory: sessionmaker[Session]) -> int:
    with factory() as session:
        return current_boundary_version(session.connection())


# --- Pure decision ---------------------------------------------------------------------------------


def _match(municipality: str, *, urban: bool) -> MunicipalityMatch:
    return MunicipalityMatch(municipality, "GT", urban, f"{municipality}-U", f"{municipality}-R")


def test_exactly_one_match_assigns_province_municipality_and_settlement_area():
    assert decide_assignment([_match("JHB", urban=True)]) == GeographicAssignment(
        province_id="GT", municipality_id="JHB", settlement_area_id="JHB-U", settlement_area=SettlementArea.URBAN
    )
    rural = decide_assignment([_match("JHB", urban=False)])
    assert (rural.settlement_area_id, rural.settlement_area, rural.is_unlocated) == ("JHB-R", SettlementArea.RURAL, False)


def test_zero_or_several_matches_leave_the_assignment_empty_and_flag_unlocated():
    outside = decide_assignment([])
    assert outside.is_unlocated and outside.unlocated_cause is UnlocatedCause.OUTSIDE_EVERY_MUNICIPALITY
    several = decide_assignment([_match("TSH", urban=False), _match("JHB", urban=True)])
    assert several.unlocated_cause is UnlocatedCause.MULTIPLE_MUNICIPALITIES
    assert several.candidate_municipality_ids == ("JHB", "TSH")
    assert several.units() == {"province_id": None, "municipality_id": None, "settlement_area_id": None, "is_unlocated": True}


# --- Assignment on creation --------------------------------------------------------------------------


def test_new_incidents_are_assigned_by_containment_through_the_celery_task(
    geo: GeoExchangeService, factory: sessionmaker[Session], tasks: AssignmentTasks
):
    ids = {name: add_incident(factory, p) for name, p in
           {"urban": P_URBAN, "rural": P_RURAL, "local": P_LOCAL, "overlap": P_OVERLAP, "outside": P_OUTSIDE}.items()}
    for incident_id in ids.values():
        assert tasks.enqueue_assignment(incident_id)
    current = version(factory)
    assert current > 0
    assert stored(factory, ids["urban"]) == ("GT", "JHB", "JHB-U", False, current)
    assert stored(factory, ids["rural"]) == ("GT", "JHB", "JHB-R", False, current)
    # Inside a Local Municipality and its District: the District is not a candidate.
    assert stored(factory, ids["local"]) == ("GT", "GT421", "GT421-R", False, current)
    assert stored(factory, ids["overlap"]) == (None, None, None, True, current)
    assert stored(factory, ids["outside"]) == (None, None, None, True, current)

    [(reason, detail)] = open_triage(factory, ids["overlap"])
    assert reason == "unlocated" and detail == {
        "cause": UnlocatedCause.MULTIPLE_MUNICIPALITIES.value,
        "candidate_municipality_ids": ["JHB", "TSH"],
    }
    assert open_triage(factory, ids["urban"]) == []

    [entry] = incident_entries(factory, ids["urban"])
    assert (entry.actor, entry.action_type, entry.occurred_at) == (ASSIGNMENT_ACTOR, "change", START)
    assert entry.previous_value == {"province_id": None, "municipality_id": None, "settlement_area_id": None, "is_unlocated": False}
    assert entry.new_value["settlement_area_id"] == "JHB-U" and entry.new_value["trigger"] == "incident created"

    # The task is idempotent: a second run changes and audits nothing.
    assert tasks.assign_incident.apply(args=[str(ids["urban"])]).get() is None
    assert len(incident_entries(factory, ids["urban"])) == 1


def test_pending_sweep_assigns_incidents_whose_task_was_lost(
    geo: GeoExchangeService, factory: sessionmaker[Session], tasks: AssignmentTasks, service: GeographicAssignmentService
):
    ids = [add_incident(factory, p) for p in (P_URBAN, P_RURAL, P_OUTSIDE)]
    assert all(stored(factory, i)[4] is None for i in ids)
    assert tasks.assign_pending.apply().get() == {"evaluated": 3, "changed": 3, "unlocated": 1}
    assert [stored(factory, i)[2] for i in ids] == ["JHB-U", "JHB-R", None]
    assert service.assign_pending().evaluated == 0
    schedule = tasks.app.conf.beat_schedule
    assert schedule[ASSIGN_PENDING_TASK]["schedule"] == 30.0 and schedule[REASSIGN_OPEN_TASK]["schedule"] == 3600.0


def test_enqueue_failure_does_not_fail_incident_creation(service: GeographicAssignmentService):
    app = Celery("roadfix-test-down", broker="memory://", set_as_current=False)
    tasks = AssignmentTasks(app, service)

    def broker_down(*_: Any, **__: Any) -> None:
        raise ConnectionError("broker unavailable")

    tasks.assign_incident.apply_async = broker_down  # type: ignore[method-assign]
    assert tasks.enqueue_assignment(UUID(int=1)) is False


# --- War_Room manual assignment and triage queue ------------------------------------------------------


@pytest.fixture
def client(service: GeographicAssignmentService) -> Iterator[TestClient]:
    def current(x_test_user: str = Header()) -> Any:
        return PRINCIPALS[x_test_user]

    app = FastAPI()
    app.include_router(create_assignment_router(service, current_principal=current))
    with TestClient(app) as test_client:
        yield test_client


def test_war_room_assigns_an_unlocated_incident_with_audit(
    geo: GeoExchangeService, factory: sessionmaker[Session], tasks: AssignmentTasks, client: TestClient, clock: ManualClock
):
    unlocated = add_incident(factory, P_OUTSIDE)
    located = add_incident(factory, P_URBAN)
    for incident_id in (unlocated, located):
        tasks.enqueue_assignment(incident_id)
    as_war_room = {"x-test-user": WAR_ROOM.subject}

    queue = client.get("/triage/unlocated", headers=as_war_room).json()
    assert queue["unlocated_count"] == 1
    assert [i["incident_id"] for i in queue["items"]] == [str(unlocated)]
    assert queue["items"][0]["cause"] == UnlocatedCause.OUTSIDE_EVERY_MUNICIPALITY.value

    url = f"/incidents/{unlocated}/geography"
    bad = client.put(url, json={"municipality_id": "JHB", "settlement_area_id": "TSH-U"}, headers=as_war_room)
    assert bad.status_code == 422 and bad.json()["detail"]["field"] == "settlement_area_id"
    district = client.put(url, json={"municipality_id": "DC42", "settlement_area_id": "GT421-U"}, headers=as_war_room)
    assert district.status_code == 422 and district.json()["detail"]["field"] == "municipality_id"
    assert client.put(url, json={"municipality_id": "JHB", "settlement_area_id": "JHB-R"}, headers={"x-test-user": TRIAGE.subject}).status_code == 403
    assert client.put(f"/incidents/{located}/geography", json={"municipality_id": "JHB", "settlement_area_id": "JHB-R"}, headers=as_war_room).status_code == 409
    assert client.put(f"/incidents/{UUID(int=7)}/geography", json={"municipality_id": "JHB", "settlement_area_id": "JHB-R"}, headers=as_war_room).status_code == 404
    assert stored(factory, unlocated)[:4] == (None, None, None, True)

    clock.advance(timedelta(minutes=5))
    ok = client.put(url, json={"municipality_id": "JHB", "settlement_area_id": "JHB-R"}, headers=as_war_room)
    assert ok.status_code == 200
    assert ok.json() == {
        "incident_id": str(unlocated),
        "province_id": "GT",
        "municipality_id": "JHB",
        "settlement_area_id": "JHB-R",
        "is_unlocated": False,
    }
    assert stored(factory, unlocated) == ("GT", "JHB", "JHB-R", False, version(factory))
    assert open_triage(factory, unlocated) == []
    entry = incident_entries(factory, unlocated)[-1]
    assert (entry.actor, entry.action_type, entry.occurred_at) == ("war-room-1", "change", START + timedelta(minutes=5))
    assert entry.previous_value == {"province_id": None, "municipality_id": None, "settlement_area_id": None, "is_unlocated": True}
    assert {k: entry.new_value[k] for k in ("province_id", "municipality_id", "settlement_area_id", "is_unlocated")} == {
        "province_id": "GT", "municipality_id": "JHB", "settlement_area_id": "JHB-R", "is_unlocated": False,
    }
    assert client.get("/triage/unlocated", headers=as_war_room).json() == {"unlocated_count": 0, "items": []}


def test_triage_queue_is_war_room_only(service: GeographicAssignmentService):
    with pytest.raises(AccessDenied):
        service.unlocated_queue(TRIAGE)


# --- Re-assignment after a boundary load -------------------------------------------------------------


def test_boundary_load_reassigns_open_incidents_and_leaves_closed_ones(
    geo: GeoExchangeService, factory: sessionmaker[Session], tasks: AssignmentTasks, service: GeographicAssignmentService
):
    rural_open = add_incident(factory, P_RURAL)
    rural_closed = add_incident(factory, P_RURAL)
    overlap = add_incident(factory, P_OVERLAP)
    urban = add_incident(factory, P_URBAN)
    outside = add_incident(factory, P_OUTSIDE)
    service.assign_pending()
    with factory() as session, session.begin():
        session.execute(text("UPDATE incident SET status = 'closed' WHERE id = :id"), {"id": rural_closed})
    first_version = version(factory)
    counts = {i: len(incident_entries(factory, i)) for i in (rural_open, rural_closed, overlap, urban, outside)}

    # JHB's urban boundary grows to the whole Metro and TSH no longer overlaps JHB. The hook
    # enqueues the re-assignment task, which runs eagerly here.
    geo.import_geojson(ADMIN, boundaries(jhb_urban=JHB, tsh=TSH))
    new_version = version(factory)
    assert new_version > first_version

    assert stored(factory, rural_open) == ("GT", "JHB", "JHB-U", False, new_version)
    assert stored(factory, overlap) == ("GT", "JHB", "JHB-U", False, new_version)
    assert open_triage(factory, overlap) == []
    assert stored(factory, urban) == ("GT", "JHB", "JHB-U", False, new_version)
    assert stored(factory, outside) == (None, None, None, True, new_version)
    assert stored(factory, rural_closed) == ("GT", "JHB", "JHB-R", False, first_version)

    for incident_id in (rural_open, overlap):
        entries = incident_entries(factory, incident_id)
        assert len(entries) == counts[incident_id] + 1
        assert entries[-1].actor == ASSIGNMENT_ACTOR and entries[-1].new_value["trigger"] == "boundary load"
    assert incident_entries(factory, rural_open)[-1].previous_value["settlement_area_id"] == "JHB-R"
    assert incident_entries(factory, overlap)[-1].previous_value["is_unlocated"] is True
    # Unchanged and closed Incidents get no entry.
    for incident_id in (urban, outside, rural_closed):
        assert len(incident_entries(factory, incident_id)) == counts[incident_id]

    # The periodic catch-up finds nothing left to do.
    assert tasks.reassign_open.apply().get() == {"evaluated": 0, "changed": 0, "unlocated": 0}


def test_periodic_reassignment_catches_up_when_the_hook_was_missed(
    factory: sessionmaker[Session], access: AccessControl, tasks: AssignmentTasks, service: GeographicAssignmentService
):
    exchange = GeoExchangeService(factory, access)  # no hook registered
    exchange.import_geojson(ADMIN, boundaries(jhb_urban=JHB_URBAN, tsh=TSH_OVERLAPPING))
    overlap = add_incident(factory, P_OVERLAP)
    service.assign_pending()
    exchange.import_geojson(ADMIN, boundaries(jhb_urban=JHB_URBAN, tsh=TSH))
    assert stored(factory, overlap)[3] is True
    assert tasks.reassign_open.apply().get() == {"evaluated": 1, "changed": 1, "unlocated": 0}
    assert stored(factory, overlap)[:4] == ("GT", "JHB", "JHB-R", False)  # outside JHB's urban boundary
