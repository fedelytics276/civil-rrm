"""Ranked list and work packages on PostGIS (Requirements 9.5, 9.6, 9.8).

Authorities ``JRA`` and ``CPT``. Incidents are placed north of a reference point so distances
between them are known to within a metre.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.config import RiskFactor
from roadfix_common.domain import Role, WorkPackageStatus
from roadfix_risk.api import create_planning_router
from roadfix_risk.planning import (
    PlanningInputInvalid,
    PlanningService,
    WorkPackageFailureReason,
    WorkPackageInvalid,
    WorkPackageRejected,
    load_work_package,
)
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
POINT = (28.1, -26.2)
M_PER_DEG_LAT = 111_320.0

JRA_MANAGER = principal_for("rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
CPT_MANAGER = principal_for("rm-CPT", [RoleBinding(Role.ROADS_MANAGER, authority_id="CPT")], mfa=True)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)

Reason = WorkPackageFailureReason


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def audit() -> AuditLog:
    return AuditLog(ManualClock(START))


@pytest.fixture
def service(factory: sessionmaker[Session], audit: AuditLog) -> PlanningService:
    return PlanningService(factory, AccessControl(factory, audit))


@pytest.fixture
def db(db_connection: Connection) -> Connection:
    for authority in ("JRA", "CPT"):
        db_connection.execute(
            text("INSERT INTO authority (id, name, authority_type) VALUES (:id, :id, 'metro road agency')"),
            {"id": authority},
        )
    return db_connection


def incident(
    db: Connection,
    *,
    north_m: float = 0.0,
    authority: str | None = "JRA",
    status: str = "verified",
    score: int | None = None,
    missing: list[str] | None = None,
    created: datetime = START,
) -> UUID:
    new_id = uuid4()
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, authority_id, created_at, updated_at, verified_at)"
            " VALUES (:id, :status, 'High', ST_SetSRID(ST_MakePoint(:x, :y), 4326), :authority, :at, :at, :at)"
        ),
        {"id": new_id, "status": status, "x": POINT[0], "y": POINT[1] + north_m / M_PER_DEG_LAT,
         "authority": authority, "at": created},
    )
    if score is not None:
        db.execute(
            text(
                "UPDATE incident SET risk_score = :score, risk_missing_factors = CAST(:missing AS text[]),"
                " risk_factors = '{}'::jsonb, risk_calculated_at = :at, risk_stale_since = NULL WHERE id = :id"
            ),
            {"id": new_id, "score": score, "missing": missing or [], "at": created},
        )
    return new_id


def link_report(db: Connection, incident_id: UUID, received: datetime) -> None:
    db.execute(
        text(
            "INSERT INTO report (reference_number, incident_id, channel, location, location_source, submitted_at,"
            " received_at) VALUES (:ref, :id, 'mobile app', ST_SetSRID(ST_MakePoint(:x, :y), 4326),"
            " 'device GPS', :at, :at)"
        ),
        {"ref": f"RF-{uuid4().hex[:8]}", "id": incident_id, "x": POINT[0], "y": POINT[1], "at": received},
    )


def count(db: Connection, sql: str, **params: Any) -> int:
    return db.execute(text(sql), params).scalar_one()


def test_ranked_list_orders_by_score_then_earliest_report(service: PlanningService, db: Connection):
    top = incident(db, score=80, created=START + timedelta(hours=2))
    later = incident(db, score=50, missing=["traffic_volume"], created=START + timedelta(hours=1))
    # Created last, but first reported (a Report merged in) before ``later``.
    earlier = incident(db, status="assigned", score=50, created=START + timedelta(hours=3))
    link_report(db, earlier, START)
    unscored = incident(db, status="scheduled")
    incident(db, status="repaired", score=99)
    incident(db, status="received")
    incident(db, authority="CPT", score=90)

    ranked = service.ranked_incidents(JRA_MANAGER)
    assert (ranked.authority_id, ranked.total) == ("JRA", 4)
    assert [i.incident_id for i in ranked.items] == [top, earlier, later, unscored]
    assert [i.rank for i in ranked.items] == [1, 2, 3, 4]
    assert ranked.items[1].reported_at == START
    partial = ranked.items[2]
    assert (partial.risk_partial, partial.risk_missing_factors) == (True, (RiskFactor.TRAFFIC_VOLUME,))
    assert (ranked.items[3].risk_score, ranked.items[3].risk_recalculation_pending) == (None, True)

    page = service.ranked_incidents(JRA_MANAGER, limit=2, offset=1)
    assert ([i.incident_id for i in page.items], [i.rank for i in page.items]) == ([earlier, later], [2, 3])
    assert service.ranked_incidents(WAR_ROOM, authority_id="CPT").total == 1
    with pytest.raises(PlanningInputInvalid):
        service.ranked_incidents(WAR_ROOM)
    with pytest.raises(AccessDenied):
        service.ranked_incidents(CPT_MANAGER, authority_id="JRA")


def test_work_package_is_created_audited_and_loaded(
    service: PlanningService, db: Connection, factory: sessionmaker[Session]
):
    first = incident(db, score=60)
    second = incident(db, north_m=150, status="scheduled", score=40)
    third = incident(db, north_m=300, status="assigned")  # 300 m from ``first``: within 300 m

    package = service.create_work_package(JRA_MANAGER, [third, first, second], 300)
    assert (package.authority_id, package.status, package.distance_m) == ("JRA", WorkPackageStatus.OPEN, 300)
    assert package.incident_ids == (third, first, second)
    assert service.work_package(JRA_MANAGER, package.work_package_id) == package
    with factory() as session:
        assert load_work_package(session.connection(), package.work_package_id, for_update=True) == package
        assert load_work_package(session.connection(), uuid4()) is None
    assert count(
        db, "SELECT count(*) FROM audit_log WHERE record_type = 'work_package' AND record_id = :id",
        id=str(package.work_package_id),
    ) == 1
    assert {i.work_package_id for i in service.ranked_incidents(JRA_MANAGER).items} == {package.work_package_id}
    with pytest.raises(AccessDenied):
        service.work_package(CPT_MANAGER, package.work_package_id)


def test_rejected_work_package_names_each_failing_incident_and_changes_nothing(
    service: PlanningService, db: Connection
):
    packaged_a, packaged_b = incident(db), incident(db, north_m=10)
    existing = service.create_work_package(JRA_MANAGER, [packaged_a, packaged_b], 50)
    ok = incident(db, north_m=20)
    repaired = incident(db, north_m=30, status="repaired")
    far = incident(db, north_m=3_000)
    foreign = incident(db, authority="CPT")
    unknown = uuid4()
    packages_before = count(db, "SELECT count(*) FROM work_package")

    with pytest.raises(WorkPackageRejected) as rejected:
        service.create_work_package(JRA_MANAGER, [ok, repaired, packaged_a, far, foreign, unknown], 1_000)
    failures = {f.incident_id: f for f in rejected.value.failures}
    assert {i: f.reasons for i, f in failures.items()} == {
        ok: (Reason.OUTSIDE_DISTANCE,),
        repaired: (Reason.NOT_OPEN, Reason.OUTSIDE_DISTANCE),
        packaged_a: (Reason.IN_OPEN_WORK_PACKAGE, Reason.OUTSIDE_DISTANCE),
        far: (Reason.OUTSIDE_DISTANCE,),
        foreign: (Reason.OTHER_AUTHORITY,),
        unknown: (Reason.NOT_FOUND,),
    }
    assert failures[far].beyond_incident_ids == (ok, repaired, packaged_a)
    assert failures[ok].beyond_incident_ids == (far,)
    assert failures[ok].farthest_distance_m == pytest.approx(2_980, rel=0.01)  # spheroid, not 111,320 m/degree
    assert failures[packaged_a].work_package_id == existing.work_package_id
    assert failures[repaired].status == "repaired"
    assert failures[foreign].status is None and failures[foreign].beyond_incident_ids == ()
    assert count(db, "SELECT count(*) FROM work_package") == packages_before
    assert count(
        db, "SELECT count(*) FROM audit_log WHERE action_type = 'rejected attempt' AND record_id = :id",
        id=str(foreign),
    ) == 1

    with pytest.raises(WorkPackageInvalid) as invalid:
        service.create_work_package(JRA_MANAGER, [ok], 40)
    assert [e.field for e in invalid.value.errors] == ["incident_ids", "distance_m"]
    with pytest.raises(WorkPackageInvalid):
        service.create_work_package(JRA_MANAGER, [ok, ok], 100)
    with pytest.raises(WorkPackageInvalid):
        service.create_work_package(JRA_MANAGER, [uuid4() for _ in range(201)], 5_001)


def test_api_status_codes(service: PlanningService, db: Connection):
    principal = {"current": JRA_MANAGER}
    app = FastAPI()
    app.include_router(create_planning_router(service, current_principal=lambda: principal["current"]))
    client = TestClient(app)
    a, b = incident(db, score=10), incident(db, north_m=math.pi, score=20)

    created = client.post("/work-packages", json={"incident_ids": [str(a), str(b)], "distance_m": 50})
    assert created.status_code == 201
    package_id = created.json()["work_package_id"]
    assert client.get(f"/work-packages/{package_id}").json()["incident_ids"] == [str(a), str(b)]
    assert client.get(f"/work-packages/{uuid4()}").status_code == 404
    again = client.post("/work-packages", json={"incident_ids": [str(a), str(b)], "distance_m": 50})
    assert again.status_code == 422
    assert {f["reasons"][0] for f in again.json()["detail"]["failures"]} == {"already in another open work package"}
    bad = client.post("/work-packages", json={"incident_ids": [str(a)], "distance_m": 10_000})
    assert [e["field"] for e in bad.json()["detail"]["errors"]] == ["incident_ids", "distance_m"]
    ranked = client.get("/planning/ranked-incidents").json()
    assert [i["incident_id"] for i in ranked["items"]] == [str(b), str(a)]
    principal["current"] = WAR_ROOM
    assert client.get("/planning/ranked-incidents").status_code == 422
