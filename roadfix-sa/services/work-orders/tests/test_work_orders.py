"""Work_Order creation on PostGIS (Requirements 10.1, 10.2, 10.8, 18.5, 24.11).

Authorities ``JRA`` and ``CPT``. The clock stands at 2026-06-01 09:00 SAST, so the assignment
date is 2026-06-01.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain import IncidentStatus, Role, WorkOrderStatus
from roadfix_common.events import InMemoryStatusChangeBus, StatusChangeCause
from roadfix_risk.planning import PlanningService, load_work_package
from roadfix_work_orders.api import create_work_order_router
from roadfix_work_orders.service import (
    WorkOrderErrorCode,
    WorkOrderFailureReason,
    WorkOrderInvalid,
    WorkOrderRejected,
    WorkOrderRequest,
    WorkOrderService,
    load_work_order,
)
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
TODAY = START.date()
POINT = (28.1, -26.2)
M_PER_DEG_LAT = 111_320.0

JRA_MANAGER = principal_for("rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
CPT_MANAGER = principal_for("rm-CPT", [RoleBinding(Role.ROADS_MANAGER, authority_id="CPT")], mfa=True)
JRA_TRIAGE = principal_for("to-JRA", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="JRA")], mfa=True)

Code = WorkOrderErrorCode
Reason = WorkOrderFailureReason


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def access(factory: sessionmaker[Session]) -> AccessControl:
    return AccessControl(factory, AuditLog(ManualClock(START)))


@pytest.fixture
def bus() -> InMemoryStatusChangeBus:
    return InMemoryStatusChangeBus()


@pytest.fixture
def service(factory: sessionmaker[Session], access: AccessControl, bus: InMemoryStatusChangeBus) -> WorkOrderService:
    return WorkOrderService(factory, access, publisher=bus)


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
    status: str = "assigned",
    awaiting: bool = False,
) -> UUID:
    new_id = uuid4()
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, authority_id, created_at, updated_at, verified_at,"
            " auto_verified_awaiting_confirmation)"
            " VALUES (:id, :status, 'High', ST_SetSRID(ST_MakePoint(:x, :y), 4326), :authority, :at, :at, :at,"
            " :awaiting)"
        ),
        {"id": new_id, "status": status, "x": POINT[0], "y": POINT[1] + north_m / M_PER_DEG_LAT,
         "authority": authority, "at": START, "awaiting": awaiting},
    )
    return new_id


def contractor(
    db: Connection,
    *,
    in_house_of: str | None = None,
    accredited: tuple[date, date] | None = (date(2025, 6, 1), date(2027, 5, 31)),
) -> UUID:
    new_id = uuid4()
    db.execute(
        text("INSERT INTO contractor (id, name, is_in_house, authority_id) VALUES (:id, :name, :in_house, :authority)"),
        {"id": new_id, "name": f"Crew {new_id.hex[:6]}", "in_house": in_house_of is not None, "authority": in_house_of},
    )
    if accredited is not None:
        db.execute(
            text(
                "INSERT INTO contractor_accreditation (contractor_id, reference, accredited_on, expires_on)"
                " VALUES (:id, :ref, :start, :end)"
            ),
            {"id": new_id, "ref": f"CIDB-{new_id.hex[:6]}", "start": accredited[0], "end": accredited[1]},
        )
    return new_id


def statuses(db: Connection, ids: list[UUID]) -> list[str]:
    rows = dict(db.execute(text("SELECT id, status FROM incident WHERE id = ANY(:ids)"), {"ids": ids}).all())
    return [rows[i] for i in ids]


def count(db: Connection, sql: str, **params: Any) -> int:
    return db.execute(text(sql), params).scalar_one()


def audit_values(db: Connection, record_type: str, record_id: object) -> list[tuple[str, Any, Any]]:
    return [
        tuple(r)
        for r in db.execute(
            text(
                "SELECT action_type, previous_value, new_value FROM audit_log"
                " WHERE record_type = :type AND record_id = :id ORDER BY id"
            ),
            {"type": record_type, "id": str(record_id)},
        )
    ]


def test_work_order_for_incidents_schedules_them_and_is_audited(
    service: WorkOrderService, db: Connection, factory: sessionmaker[Session], bus: InMemoryStatusChangeBus
):
    first, second = incident(db), incident(db, north_m=50, status="verified")
    acme = contractor(db, accredited=(date(2025, 6, 1), TODAY))  # expiry on the assignment date still covers it

    order = service.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=[second, first], contractor_id=acme))

    assert (order.authority_id, order.status, order.contractor_id, order.in_house) == (
        "JRA", WorkOrderStatus.OPEN, acme, False
    )
    assert order.accreditation_id is not None and order.work_package_id is None
    assert order.incident_ids == (second, first)
    assert (order.created_by, order.created_at, order.closed_at) == ("rm-JRA", START, None)
    assert (order.config.authority_id, order.config.version) == ("JRA", 0)
    assert statuses(db, [first, second]) == ["scheduled", "scheduled"]
    with factory() as session:
        assert load_work_order(session.connection(), order.work_order_id, for_update=True) == order
        assert load_work_order(session.connection(), uuid4()) is None

    [(action, _, created)] = audit_values(db, "work_order", order.work_order_id)
    assert action == "create"
    assert (created["contractor_id"], created["incident_ids"]) == (str(acme), [str(second), str(first)])
    [(action, previous, new)] = audit_values(db, "incident", second)
    assert (action, previous, new["status"], new["work_order_id"]) == (
        "change", {"status": "verified"}, "scheduled", str(order.work_order_id)
    )
    assert [(e.incident_id, e.previous_status, e.new_status, e.cause, e.work_order_id) for e in bus.events] == [
        (second, IncidentStatus.VERIFIED, IncidentStatus.SCHEDULED, StatusChangeCause.WORK_ORDER_CREATED, order.work_order_id),
        (first, IncidentStatus.ASSIGNED, IncidentStatus.SCHEDULED, StatusChangeCause.WORK_ORDER_CREATED, order.work_order_id),
    ]


def test_work_order_for_a_work_package_closes_it(
    service: WorkOrderService, db: Connection, factory: sessionmaker[Session], access: AccessControl
):
    planning = PlanningService(factory, access)
    members = [incident(db), incident(db, north_m=20)]
    package = planning.create_work_package(JRA_MANAGER, members, 100)
    team = contractor(db, in_house_of="JRA", accredited=None)

    order = service.create_work_order(
        JRA_MANAGER, WorkOrderRequest(work_package_id=package.work_package_id, contractor_id=team)
    )
    assert (order.work_package_id, order.incident_ids, order.in_house, order.accreditation_id) == (
        package.work_package_id, tuple(members), True, None
    )
    with factory() as session:
        closed = load_work_package(session.connection(), package.work_package_id)
    assert closed is not None and (closed.status, closed.closed_at) == ("closed", START)
    [(_, _, package_entry)] = [v for v in audit_values(db, "work_package", package.work_package_id) if v[0] == "change"]
    assert (package_entry["status"], package_entry["work_order_id"]) == ("closed", str(order.work_order_id))

    with pytest.raises(WorkOrderRejected) as again:
        service.create_work_order(JRA_MANAGER, WorkOrderRequest(work_package_id=package.work_package_id, contractor_id=team))
    assert [e.code for e in again.value.errors] == [Code.WORK_PACKAGE_CLOSED]
    assert {f.incident_id: f.reasons for f in again.value.failures} == {
        m: (Reason.NOT_ELIGIBLE_STATUS, Reason.ON_OPEN_WORK_ORDER) for m in members
    }


@pytest.mark.parametrize(
    ("accredited", "detail"),
    [
        (None, "no accreditation record"),
        ((date(2024, 6, 1), date(2026, 5, 31)), "expired on 2026-05-31"),
        ((date(2026, 6, 2), date(2028, 6, 1)), "starts on 2026-06-02"),
    ],
)
def test_contractor_not_currently_accredited_is_refused_and_nothing_changes(
    service: WorkOrderService, db: Connection, accredited: tuple[date, date] | None, detail: str
):
    target = incident(db)
    acme = contractor(db, accredited=accredited)
    with pytest.raises(WorkOrderRejected) as rejected:
        service.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=[target], contractor_id=acme))
    [error] = rejected.value.errors
    assert (error.field, error.code) == ("contractor_id", Code.NOT_ACCREDITED)
    assert "is not currently accredited" in error.message and detail in error.message
    assert rejected.value.failures == ()
    assert statuses(db, [target]) == ["assigned"]
    assert count(db, "SELECT count(*) FROM work_order") == 0


def test_ineligible_incidents_are_each_named_and_no_work_order_is_created(service: WorkOrderService, db: Connection):
    acme = contractor(db)
    on_order = incident(db)
    existing = service.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=[on_order], contractor_id=acme))
    # An Incident moved back to "assigned" while still on an open Work_Order is still refused.
    db.execute(text("UPDATE incident SET status = 'assigned' WHERE id = :id"), {"id": on_order})
    ok = incident(db)
    received = incident(db, status="received")
    repaired = incident(db, status="repaired")
    awaiting = incident(db, status="verified", awaiting=True)
    foreign = incident(db, authority="CPT")
    unknown = uuid4()
    orders_before = count(db, "SELECT count(*) FROM work_order")
    selection = [ok, received, repaired, on_order, awaiting, foreign, unknown]

    with pytest.raises(WorkOrderRejected) as rejected:
        service.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=selection, contractor_id=acme))
    assert rejected.value.errors == ()
    failures = {f.incident_id: f for f in rejected.value.failures}
    assert {i: f.reasons for i, f in failures.items()} == {
        received: (Reason.NOT_ELIGIBLE_STATUS,),
        repaired: (Reason.NOT_ELIGIBLE_STATUS,),
        on_order: (Reason.ON_OPEN_WORK_ORDER,),
        awaiting: (Reason.AWAITING_CONFIRMATION,),
        foreign: (Reason.OTHER_AUTHORITY,),
        unknown: (Reason.NOT_FOUND,),
    }
    assert failures[on_order].work_order_id == existing.work_order_id
    assert "A Triage_Officer must confirm the Incident before dispatch" in failures[awaiting].message
    assert count(db, "SELECT count(*) FROM work_order") == orders_before
    assert statuses(db, [ok, received, awaiting, foreign]) == ["assigned", "received", "verified", "assigned"]
    assert count(
        db, "SELECT count(*) FROM audit_log WHERE action_type = 'rejected attempt' AND record_id = :id", id=str(foreign)
    ) == 1


def test_assignee_and_authority_checks(service: WorkOrderService, db: Connection):
    target = incident(db)
    cpt_team = contractor(db, in_house_of="CPT", accredited=None)
    with pytest.raises(WorkOrderRejected) as rejected:
        service.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=[target], contractor_id=cpt_team))
    assert [e.code for e in rejected.value.errors] == [Code.IN_HOUSE_TEAM_OF_OTHER_AUTHORITY]
    with pytest.raises(WorkOrderRejected) as rejected:
        service.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=[target], contractor_id=uuid4()))
    assert [e.code for e in rejected.value.errors] == [Code.UNKNOWN_ASSIGNEE]
    with pytest.raises(WorkOrderInvalid):
        service.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=[target]))
    with pytest.raises(AccessDenied):
        service.create_work_order(CPT_MANAGER, WorkOrderRequest(incident_ids=[target], contractor_id=cpt_team, authority_id="JRA"))
    with pytest.raises(AccessDenied):
        service.create_work_order(JRA_TRIAGE, WorkOrderRequest(incident_ids=[target], contractor_id=cpt_team))
    assert statuses(db, [target]) == ["assigned"]
    assert count(db, "SELECT count(*) FROM work_order") == 0


def test_api_status_codes(service: WorkOrderService, db: Connection):
    principal = {"current": JRA_MANAGER}
    app = FastAPI()
    app.include_router(create_work_order_router(service, current_principal=lambda: principal["current"]))
    client = TestClient(app)
    acme = contractor(db)
    target = incident(db)

    created = client.post("/work-orders", json={"incident_ids": [str(target)], "contractor_id": str(acme)})
    assert created.status_code == 201
    body = created.json()
    assert (body["status"], body["incident_ids"], body["contractor_id"]) == ("open", [str(target)], str(acme))

    again = client.post("/work-orders", json={"incident_ids": [str(target)], "contractor_id": str(acme)})
    assert again.status_code == 422
    assert again.json()["detail"]["failures"][0]["reasons"] == ["not verified or assigned", "already on another open Work_Order"]
    bad = client.post("/work-orders", json={"incident_ids": []})
    assert bad.status_code == 422
    assert [e["code"] for e in bad.json()["detail"]["errors"]] == ["incident_count", "missing_assignee"]
    principal["current"] = JRA_TRIAGE
    assert client.post("/work-orders", json={"incident_ids": [str(target)], "contractor_id": str(acme)}).status_code == 403
