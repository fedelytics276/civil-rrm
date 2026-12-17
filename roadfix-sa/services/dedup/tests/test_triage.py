"""Triage_Officer verify, reject and merge (Requirements 5.5-5.9) and the triage Authority scope (17.2).

Incidents are created through the Reporting_Service and Dedup_Service, then placed in a small
Gauteng boundary set by the real geographic assignment job.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth import (
    AccessControl,
    AccessDenied,
    DenialReason,
    Principal,
    Role,
    RoleBinding,
    principal_for,
)
from roadfix_common.domain import RejectionReason, Severity
from roadfix_common.events import InMemoryStatusChangeBus, StatusChangeCause
from roadfix_dedup import (
    IncidentNotFound,
    TriageInputInvalid,
    TriageService,
    TriageStateConflict,
    create_triage_router,
    linked_reporters,
)
from roadfix_db.seed import load_geographic_seed
from roadfix_geo_io.assignment import GeographicAssignmentService
from roadfix_geo_io.importer import GeoExchangeService

ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)


def officer(authority_id: str) -> Principal:
    return principal_for(f"to-{authority_id}", [RoleBinding(Role.TRIAGE_OFFICER, authority_id=authority_id)], mfa=True)


JRA = officer("JRA")
TSH_OFFICER = officer("TSH-ROADS")

JHB_POINT = (28.1, -26.2)  # Johannesburg Metro
LOCAL_POINT = (28.5, -26.2)  # Local Municipality GT421 in District DC42
OUTSIDE = (30.0, -29.0)  # outside every boundary: unlocated


def box(x0: float, y0: float, x1: float, y1: float) -> dict[str, Any]:
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def feature(unit_id: str, geometry: dict[str, Any], **props: Any) -> dict[str, Any]:
    return {"type": "Feature", "id": unit_id, "geometry": geometry, "properties": props}


def host(unit_id: str, kind: str, geometry: dict[str, Any], **props: Any) -> list[dict[str, Any]]:
    return [
        feature(unit_id, geometry, name=unit_id, level="Municipality", parent_id="GT", municipality_type=kind, **props),
        *(
            feature(f"{unit_id}-{a[0]}", geometry, name=f"{unit_id} {a}", level="Settlement_Area", parent_id=unit_id, settlement_area=a)
            for a in ("Urban", "Rural")
        ),
    ]


BOUNDARIES = json.dumps(
    {
        "type": "FeatureCollection",
        "features": [
            *host("JHB", "Metro", box(28.0, -26.3, 28.2, -26.1)),
            *host("TSH", "Metro", box(28.2, -26.3, 28.35, -26.1)),
            feature("DC42", box(28.4, -26.3, 28.8, -26.1), name="DC42", level="Municipality", parent_id="GT", municipality_type="District"),
            *host("GT421", "Local", box(28.4, -26.3, 28.6, -26.1), district_id="DC42"),
        ],
    }
)


def offset(point: tuple[float, float], metres_east: float) -> tuple[float, float]:
    return point[0] + metres_east / (111_320.0 * math.cos(math.radians(point[1]))), point[1]


def add_authority(connection: Connection, authority_id: str, kind: str, unit: str) -> None:
    connection.execute(
        text("INSERT INTO authority (id, name, authority_type, geographic_unit_id) VALUES (:id, :id, :kind, :unit)"),
        {"id": authority_id, "kind": kind, "unit": unit},
    )


@pytest.fixture
def access(factory: sessionmaker[Session], audit: AuditLog) -> AccessControl:
    return AccessControl(factory, audit)


@pytest.fixture
def geography(db_connection: Connection, factory: sessionmaker[Session], access: AccessControl) -> GeographicAssignmentService:
    load_geographic_seed(db_connection)
    GeoExchangeService(factory, access).import_geojson(ADMIN, BOUNDARIES)
    add_authority(db_connection, "JRA", "metro road agency", "JHB")
    add_authority(db_connection, "TSH-ROADS", "metro road agency", "TSH")
    add_authority(db_connection, "GT-ROADS", "provincial roads department", "GT")
    add_authority(db_connection, "SANRAL", "SANRAL", "ZA")
    return GeographicAssignmentService(factory, access)


@pytest.fixture
def bus() -> InMemoryStatusChangeBus:
    return InMemoryStatusChangeBus()


@pytest.fixture
def triage(factory: sessionmaker[Session], access: AccessControl, bus: InMemoryStatusChangeBus) -> TriageService:
    return TriageService(factory, access, publisher=bus)


@pytest.fixture
def incident_at(
    submit: Callable[..., UUID], factory: sessionmaker[Session], geography: GeographicAssignmentService
) -> Callable[..., UUID]:
    """A received Incident created from a Report at ``point`` and geographically assigned."""

    def _incident_at(point: tuple[float, float], *, reporter_subject: str | None = None) -> UUID:
        report_id = submit(point, reporter_subject=reporter_subject)
        incident_id = incident_of_report(factory, report_id)
        geography.assign_incident(incident_id)
        return incident_id

    return _incident_at


def incident_of_report(factory: sessionmaker[Session], report_id: UUID) -> UUID:
    with factory() as session:
        return session.execute(text("SELECT incident_id FROM report WHERE id = :id"), {"id": report_id}).scalar_one()


def incident(factory: sessionmaker[Session], incident_id: UUID) -> Any:
    with factory() as session:
        return session.execute(
            text(
                "SELECT status, severity, rejection_reason, verified_at, linked_report_count, authority_id"
                " FROM incident WHERE id = :id"
            ),
            {"id": incident_id},
        ).one()


def audit_entries(factory: sessionmaker[Session], record_type: str, record_id: UUID) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT id, actor, action_type, previous_value, new_value FROM audit_log"
                " WHERE record_type = :type AND record_id = :id ORDER BY id"
            ),
            {"type": record_type, "id": str(record_id)},
        ).all()


def report_ids(factory: sessionmaker[Session], incident_id: UUID) -> set[UUID]:
    with factory() as session:
        return set(session.execute(text("SELECT id FROM report WHERE incident_id = :id"), {"id": incident_id}).scalars())


# --- Verify (5.6, 5.9) ---------------------------------------------------------------------------


def test_verify_sets_status_and_severity_audits_and_publishes(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session], bus: InMemoryStatusChangeBus
):
    incident_id = incident_at(JHB_POINT)

    outcome = triage.verify(JRA, incident_id, "High")

    assert (outcome.previous_status, outcome.status, outcome.severity) == ("received", "verified", Severity.HIGH)
    row = incident(factory, incident_id)
    assert (row.status, row.severity, row.verified_at is not None) == ("verified", "High", True)
    entry = audit_entries(factory, "incident", incident_id)[-1]
    assert (entry.actor, entry.action_type) == ("to-JRA", "change")
    assert entry.previous_value == {"status": "received", "severity": None}
    assert (entry.new_value["status"], entry.new_value["severity"]) == ("verified", "High")
    [event] = bus.events
    assert (event.incident_id, event.previous_status, event.new_status) == (incident_id, "received", "verified")
    assert (event.cause, event.severity, event.audit_entry_id, event.actor) == (
        StatusChangeCause.VERIFIED,
        Severity.HIGH,
        entry.id,
        "to-JRA",
    )


@pytest.mark.parametrize(
    ("severity", "message"),
    [(None, "Severity is required"), ("", "Severity is required"), ("Severe", "not a valid Severity"), ("high", "not a valid Severity")],
)
def test_verify_without_a_valid_severity_is_refused_and_changes_nothing(
    triage: TriageService,
    incident_at: Callable[..., UUID],
    factory: sessionmaker[Session],
    bus: InMemoryStatusChangeBus,
    severity: str | None,
    message: str,
):
    incident_id = incident_at(JHB_POINT)
    before = len(audit_entries(factory, "incident", incident_id))

    with pytest.raises(TriageInputInvalid) as refused:
        triage.verify(JRA, incident_id, severity)

    assert refused.value.field == "severity" and message in refused.value.message
    assert "Low, Medium, High or Critical" in refused.value.message
    assert incident(factory, incident_id).status == "received"
    assert len(audit_entries(factory, "incident", incident_id)) == before and bus.events == ()


def test_only_received_incidents_can_be_verified(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session]
):
    incident_id = incident_at(JHB_POINT)
    triage.verify(JRA, incident_id, "Low")

    with pytest.raises(TriageStateConflict):
        triage.verify(JRA, incident_id, "Critical")
    with pytest.raises(IncidentNotFound):
        triage.verify(JRA, uuid4(), "Low")
    assert incident(factory, incident_id).severity == "Low"


# --- Reject (5.5, 5.8) ---------------------------------------------------------------------------


def test_reject_keeps_reports_audits_the_reason_and_publishes(
    triage: TriageService,
    incident_at: Callable[..., UUID],
    submit: Callable[..., UUID],
    factory: sessionmaker[Session],
    bus: InMemoryStatusChangeBus,
):
    incident_id = incident_at(JHB_POINT, reporter_subject="citizen-1")
    submit(offset(JHB_POINT, 5), reporter_subject="citizen-2")  # merged by the Dedup_Service
    reports = report_ids(factory, incident_id)

    outcome = triage.reject(JRA, incident_id, "private property")

    assert (outcome.status, outcome.rejection_reason, outcome.linked_report_count) == (
        "rejected",
        RejectionReason.PRIVATE_PROPERTY,
        2,
    )
    row = incident(factory, incident_id)
    assert (row.status, row.rejection_reason, row.linked_report_count) == ("rejected", "private property", 2)
    assert report_ids(factory, incident_id) == reports and len(reports) == 2
    entry = audit_entries(factory, "incident", incident_id)[-1]
    assert entry.previous_value == {"status": "received", "rejection_reason": None}
    assert (entry.new_value["status"], entry.new_value["rejection_reason"]) == ("rejected", "private property")
    [event] = bus.events
    assert (event.new_status, event.rejection_reason, event.cause) == (
        "rejected",
        RejectionReason.PRIVATE_PROPERTY,
        StatusChangeCause.REJECTED,
    )
    with factory() as session:  # the Notification_Service's recipients for the reason
        assert {r.subject for r in linked_reporters(session, incident_id)} == {"citizen-1", "citizen-2"}


@pytest.mark.parametrize(
    ("reason", "message"),
    [(None, "rejection reason is required"), (" ", "rejection reason is required"), ("other road defect", "not a valid"), ("spam", "not a valid")],
)
def test_reject_without_a_valid_reason_is_refused_and_changes_nothing(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session], reason: str | None, message: str
):
    incident_id = incident_at(JHB_POINT)

    with pytest.raises(TriageInputInvalid) as refused:
        triage.reject(JRA, incident_id, reason)

    assert refused.value.field == "reason" and message in refused.value.message
    assert '"not a pothole", "duplicate" or "private property"' in refused.value.message
    assert incident(factory, incident_id).status == "received"


def test_scheduled_or_rejected_incidents_cannot_be_rejected(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session]
):
    scheduled = incident_at(JHB_POINT)
    with factory.begin() as session:
        session.execute(text("UPDATE incident SET status = 'scheduled' WHERE id = :id"), {"id": scheduled})
    rejected = incident_at(offset(JHB_POINT, 500))
    triage.reject(JRA, rejected, "not a pothole")

    for incident_id in (scheduled, rejected):
        with pytest.raises(TriageStateConflict):
            triage.reject(JRA, incident_id, "duplicate")
    assert incident(factory, rejected).rejection_reason == "not a pothole"


# --- Merge (5.7) ---------------------------------------------------------------------------------


def test_merge_relinks_reports_and_rejects_the_duplicate(
    triage: TriageService,
    incident_at: Callable[..., UUID],
    submit: Callable[..., UUID],
    factory: sessionmaker[Session],
    bus: InMemoryStatusChangeBus,
):
    survivor = incident_at(JHB_POINT, reporter_subject="citizen-1")
    duplicate = incident_at(offset(JHB_POINT, 40), reporter_subject="citizen-2")
    submit(offset(JHB_POINT, 45), reporter_subject="citizen-3")  # second Report of the duplicate
    moved = report_ids(factory, duplicate)
    all_reports = report_ids(factory, survivor) | moved
    triage.verify(JRA, survivor, "Medium")
    bus_before = len(bus.events)

    outcome = triage.merge(JRA, [duplicate, survivor], survivor)

    assert (outcome.surviving_incident_id, outcome.duplicate_incident_id, outcome.linked_report_count) == (
        survivor,
        duplicate,
        3,
    )
    assert set(outcome.moved_report_ids) == moved and len(moved) == 2
    assert report_ids(factory, survivor) == all_reports and report_ids(factory, duplicate) == set()
    kept, gone = incident(factory, survivor), incident(factory, duplicate)
    assert (kept.status, kept.severity, kept.linked_report_count) == ("verified", "Medium", 3)
    assert (gone.status, gone.rejection_reason, gone.linked_report_count) == ("rejected", "duplicate", 0)
    with factory() as session:
        assert {r.subject for r in linked_reporters(session, survivor)} == {"citizen-1", "citizen-2", "citizen-3"}

    survivor_entry = audit_entries(factory, "incident", survivor)[-1]
    assert survivor_entry.previous_value == {"linked_report_count": 1}
    assert survivor_entry.new_value["linked_report_count"] == 3
    assert survivor_entry.new_value["merged_incident_id"] == str(duplicate)
    duplicate_entry = audit_entries(factory, "incident", duplicate)[-1]
    assert (duplicate_entry.new_value["status"], duplicate_entry.new_value["rejection_reason"]) == ("rejected", "duplicate")
    assert duplicate_entry.new_value["surviving_incident_id"] == str(survivor)
    for report_id in moved:
        link = audit_entries(factory, "report", report_id)[-1]
        assert (link.actor, link.previous_value, link.new_value["incident_id"]) == (
            "to-JRA",
            {"incident_id": str(duplicate)},
            str(survivor),
        )
    [event] = bus.events[bus_before:]
    assert (event.incident_id, event.new_status, event.cause, event.surviving_incident_id) == (
        duplicate,
        "rejected",
        StatusChangeCause.MERGED,
        survivor,
    )
    assert event.rejection_reason is RejectionReason.DUPLICATE


@pytest.mark.parametrize(
    ("ids", "surviving", "field"),
    [
        (None, None, "incident_ids"),
        ("one", None, "incident_ids"),
        ("same", "first", "incident_ids"),
        ("pair", None, "surviving_incident_id"),
        ("pair", "other", "surviving_incident_id"),
    ],
)
def test_malformed_merge_is_refused(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session], ids: str | None, surviving: str | None, field: str
):
    a, b = incident_at(JHB_POINT), incident_at(offset(JHB_POINT, 500))
    incident_ids = {None: None, "one": [a], "same": [a, a], "pair": [a, b]}[ids]
    surviving_id = {None: None, "first": a, "other": uuid4()}[surviving]

    with pytest.raises(TriageInputInvalid) as refused:
        triage.merge(JRA, incident_ids, surviving_id)

    assert refused.value.field == field
    assert incident(factory, a).status == incident(factory, b).status == "received"


def test_merge_needs_an_open_survivor_and_a_triage_stage_duplicate(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session]
):
    a, b = incident_at(JHB_POINT), incident_at(offset(JHB_POINT, 500))
    triage.reject(JRA, b, "not a pothole")

    with pytest.raises(TriageStateConflict):
        triage.merge(JRA, [a, b], a)  # the duplicate is already rejected
    with pytest.raises(TriageStateConflict):
        triage.merge(JRA, [a, b], b)  # the survivor is closed
    with pytest.raises(IncidentNotFound):
        triage.merge(JRA, [a, uuid4()], a)
    assert report_ids(factory, a) and incident(factory, a).status == "received"


# --- Authority scope (17.2) ----------------------------------------------------------------------


def test_unrouted_incident_belongs_to_the_authority_of_its_municipality(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session]
):
    incident_id = incident_at(JHB_POINT)

    for principal in (TSH_OFFICER, officer("GT-ROADS"), officer("SANRAL")):
        with pytest.raises(AccessDenied) as denied:
            triage.verify(principal, incident_id, "High")
        assert denied.value.reason is DenialReason.OUTSIDE_AUTHORITY_SCOPE
    assert incident(factory, incident_id).status == "received"

    triage.verify(JRA, incident_id, "High")


def test_routed_incident_belongs_to_its_assigned_authority(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session]
):
    incident_id = incident_at(JHB_POINT)
    with factory.begin() as session:
        session.execute(text("UPDATE incident SET status = 'assigned', authority_id = 'SANRAL' WHERE id = :id"), {"id": incident_id})

    with pytest.raises(AccessDenied):
        triage.reject(JRA, incident_id, "not a pothole")
    triage.reject(officer("SANRAL"), incident_id, "not a pothole")


def test_local_municipality_without_an_authority_falls_back_to_district_then_province(
    triage: TriageService, incident_at: Callable[..., UUID], db_connection: Connection
):
    with_province = incident_at(LOCAL_POINT)
    with pytest.raises(AccessDenied):
        triage.verify(officer("SANRAL"), with_province, "Low")
    triage.verify(officer("GT-ROADS"), with_province, "Low")

    add_authority(db_connection, "DC42-ROADS", "district municipality", "DC42")
    with_district = incident_at(offset(LOCAL_POINT, 500))
    with pytest.raises(AccessDenied):
        triage.verify(officer("GT-ROADS"), with_district, "Low")
    triage.verify(officer("DC42-ROADS"), with_district, "Low")


def test_unlocated_incident_has_no_triage_authority_and_other_roles_are_refused(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session]
):
    unlocated = incident_at(OUTSIDE)

    for principal in (JRA, officer("SANRAL"), WAR_ROOM):
        with pytest.raises(AccessDenied):
            triage.verify(principal, unlocated, "High")
    assert incident(factory, unlocated).status == "received"


def test_merge_requires_both_incidents_in_scope(
    triage: TriageService, incident_at: Callable[..., UUID], factory: sessionmaker[Session]
):
    jhb, tsh = incident_at(JHB_POINT), incident_at((28.3, -26.2))

    with pytest.raises(AccessDenied):
        triage.merge(JRA, [jhb, tsh], jhb)
    assert incident(factory, tsh).status == "received" and report_ids(factory, tsh)


# --- API -----------------------------------------------------------------------------------------


def test_api_returns_field_errors_and_outcomes(triage: TriageService, incident_at: Callable[..., UUID]):
    app = FastAPI()
    app.include_router(create_triage_router(triage, current_principal=lambda: JRA))
    client = TestClient(app)
    incident_id, other = incident_at(JHB_POINT), incident_at(offset(JHB_POINT, 500))

    missing = client.post(f"/incidents/{incident_id}/verify", json={})
    assert missing.status_code == 422
    assert missing.json()["detail"]["field"] == "severity"
    invalid = client.post(f"/incidents/{incident_id}/reject", json={"reason": "spam"})
    assert (invalid.status_code, invalid.json()["detail"]["field"]) == (422, "reason")
    assert client.post(f"/incidents/{uuid4()}/verify", json={"severity": "Low"}).status_code == 404

    verified = client.post(f"/incidents/{incident_id}/verify", json={"severity": "Critical"})
    assert verified.status_code == 200
    assert (verified.json()["status"], verified.json()["severity"]) == ("verified", "Critical")
    assert client.post(f"/incidents/{incident_id}/verify", json={"severity": "Low"}).status_code == 409

    merged = client.post(
        "/incidents/merge", json={"incident_ids": [str(incident_id), str(other)], "surviving_incident_id": str(incident_id)}
    )
    assert merged.status_code == 200
    assert (merged.json()["duplicate_incident_id"], merged.json()["linked_report_count"]) == (str(other), 2)
    assert client.post("/incidents/merge", json={"incident_ids": [str(incident_id)]}).json()["detail"]["field"] == "incident_ids"
    assert client.post(f"/incidents/{other}/reject", json={"reason": "duplicate"}).status_code == 409


# --- Triage queue ---------------------------------------------------------------------------------


def test_queue_lists_received_incidents_of_the_triage_authority_only(
    triage: TriageService, incident_at: Callable[..., UUID]
):
    first, second = incident_at(JHB_POINT), incident_at(offset(JHB_POINT, 500))
    tsh = incident_at((28.3, -26.2))
    incident_at(OUTSIDE)  # unlocated: in no Authority's queue
    triage.verify(JRA, second, "Low")  # no longer received

    queue = triage.queue(JRA)
    assert (queue.authority_id, queue.total) == ("JRA", 1)
    assert [i.incident_id for i in queue.items] == [first]
    assert queue.items[0].municipality_id == "JHB" and queue.items[0].linked_report_count == 1
    assert queue.items[0].reference_number
    assert [i.incident_id for i in triage.queue(TSH_OFFICER).items] == [tsh]

    with pytest.raises(AccessDenied):
        triage.queue(JRA, authority_id="TSH-ROADS")
    with pytest.raises(AccessDenied):
        triage.queue(WAR_ROOM, authority_id="JRA")  # the War_Room does not triage
    with pytest.raises(TriageInputInvalid):
        triage.queue(JRA, limit=0)


def test_queue_api_returns_the_list(triage: TriageService, incident_at: Callable[..., UUID]):
    app = FastAPI()
    app.include_router(create_triage_router(triage, current_principal=lambda: JRA))
    client = TestClient(app)
    incident_id = incident_at(JHB_POINT)

    response = client.get("/triage/incidents")
    assert response.status_code == 200
    body = response.json()
    assert (body["authority_id"], body["total"], body["items"][0]["incident_id"]) == ("JRA", 1, str(incident_id))
    assert client.get("/triage/incidents", params={"limit": 0}).status_code == 422
