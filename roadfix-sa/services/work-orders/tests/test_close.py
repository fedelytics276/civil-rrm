"""Repair records, Work_Order closure and planned closures (Requirements 10.3-10.7, 10.9, 10.11, 26.10).

The first tests are pure checks; the rest run on PostGIS with Authorities ``JRA`` and ``CPT``.
The clock stands at 2026-06-01 09:00 SAST. Incidents lie at ``POINT``; evidence photos are
built like the in-app camera's, with EXIF GPS and capture time.
"""

from __future__ import annotations

import base64
import io
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from PIL.ExifTags import GPS, Base
from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain import IncidentStatus, RepairMethod, Role, WorkOrderStatus
from roadfix_common.events import InMemoryStatusChangeBus, StatusChangeCause
from roadfix_common.work_order_events import (
    InMemoryWorkOrderEventBus,
    PlannedClosureRecorded,
    WorkOrderClosed,
)
from roadfix_reporting.photos import InMemoryPhotoStore
from roadfix_work_orders.api import create_work_order_router
from roadfix_work_orders.close import (
    CloseItem,
    CloseReason,
    CloseRequest,
    EvidencePhoto,
    IncidentNotOnWorkOrder,
    PlannedClosureIn,
    PlannedClosureRejected,
    RepairCostIn,
    RepairRecordRejected,
    WorkOrderCloseRejected,
    WorkOrderClosingService,
    WorkOrderNotFound,
    WorkOrderNotOpen,
    close_request_errors,
    cost_problems,
    evidence_problems,
    validate_planned_closure,
    validate_repair_record,
)
from roadfix_work_orders.service import WorkOrder, WorkOrderRequest, WorkOrderService
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
POINT = (28.1, -26.2)  # (longitude, latitude)
M_PER_DEG_LAT = 111_320.0

JRA_MANAGER = principal_for("rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
CPT_MANAGER = principal_for("rm-CPT", [RoleBinding(Role.ROADS_MANAGER, authority_id="CPT")], mfa=True)


# --- Photos and payloads ------------------------------------------------------------------------


def _dms(value: float) -> tuple[float, float, float]:
    total = round(abs(value) * 3600, 4)  # whole arc-seconds first, so seconds never round up to 60
    degrees, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return float(degrees), float(minutes), round(seconds, 4)


def jpeg(*, north_m: float = 0.0, taken: str = "2026:06:01 08:10:00", gps: bool = True) -> bytes:
    exif = Image.Exif()
    if gps:
        longitude, latitude = POINT[0], POINT[1] + north_m / M_PER_DEG_LAT
        exif[Base.GPSInfo] = {
            GPS.GPSLatitudeRef: "S" if latitude < 0 else "N",
            GPS.GPSLatitude: _dms(latitude),
            GPS.GPSLongitudeRef: "E",
            GPS.GPSLongitude: _dms(longitude),
        }
    exif[Base.ExifOffset] = {Base.DateTimeOriginal: taken, Base.OffsetTimeOriginal: "+02:00"}
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), (90, 90, 90)).save(buffer, "JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def photo(**kwargs: Any) -> dict[str, str]:
    return {"content_type": "image/jpeg", "data": base64.b64encode(jpeg(**kwargs)).decode("ascii")}


def record_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "arrived_at": "2026-06-01T08:00:00+02:00",
        "repair_method": RepairMethod.HOT_MIX_PATCH.value,
        "materials": [{"name": "Hot-mix asphalt", "quantity": "0.4", "unit": "t"}, {"name": "Tack coat"}],
        "area_m2": "1.50",
        "crew": ["T. Mokoena", "S. Naidoo"],
        "before_photo": photo(taken="2026:06:01 08:05:00"),
        "after_photo": photo(taken="2026:06:01 08:40:00", north_m=5),
    }
    body.update(overrides)
    return body


def evidence(kind: str, *, distance_m: float = 2.0, minute: int = 5) -> EvidencePhoto:
    return EvidencePhoto(
        kind=kind,
        captured_at=datetime(2026, 6, 1, 8, minute, tzinfo=SAST),
        longitude=POINT[0],
        latitude=POINT[1],
        distance_m=distance_m,
        sha256="00" * 32,
        byte_size=1,
        storage_key=f"k-{kind}",
    )


# --- Pure checks --------------------------------------------------------------------------------


def test_valid_repair_record_reads_photo_metadata():
    record = validate_repair_record(record_body())
    assert (record.repair_method, record.area_m2, record.crew) == (
        RepairMethod.HOT_MIX_PATCH, Decimal("1.50"), ("T. Mokoena", "S. Naidoo")
    )
    assert record.arrived_at == datetime(2026, 6, 1, 8, 0, tzinfo=SAST)
    assert record.before_photo is not None and record.after_photo is not None
    assert record.before_photo.metadata.captured_at == datetime(2026, 6, 1, 8, 5, tzinfo=SAST)
    assert record.digest == validate_repair_record(record_body()).digest
    assert record.digest != validate_repair_record(record_body(area_m2="1.51")).digest
    assert not RepairMethod.HOT_MIX_PATCH.is_temporary and RepairMethod.TEMPORARY_COLD_MIX.is_temporary


def test_repair_record_names_each_failing_field():
    with pytest.raises(RepairRecordRejected) as rejected:
        validate_repair_record(
            record_body(
                repair_method="tar and gravel",
                area_m2="1000.01",
                materials=[],
                crew=[],
                before_photo=photo(gps=False),
                arrived_at="2026-06-01T08:00:00",
            )
        )
    errors = {e.field: e.message for e in rejected.value.errors}
    assert set(errors) == {"arrived_at", "repair_method", "area_m2", "materials", "crew", "before_photo"}
    assert 'The repair method "tar and gravel" is not approved' in errors["repair_method"]
    assert "0.01 to 1,000.00 square metres" in errors["area_m2"]
    assert "GPS location" in errors["before_photo"]
    for area in ("0.01", "1000.00"):
        assert validate_repair_record(record_body(area_m2=area)).area_m2 == Decimal(area)
    for area in ("0.00", "0.005"):
        with pytest.raises(RepairRecordRejected):
            validate_repair_record(record_body(area_m2=area))


def test_evidence_and_cost_problems():
    assert evidence_problems(evidence("before"), evidence("after", distance_m=30.0, minute=5)) == []
    problems = evidence_problems(evidence("before", distance_m=30.5, minute=9), evidence("after", minute=8))
    assert [(p.item, p.reason) for p in problems] == [
        (CloseItem.BEFORE_PHOTO, CloseReason.TOO_FAR),
        (CloseItem.AFTER_PHOTO, CloseReason.OUT_OF_ORDER),
    ]
    assert [(p.item, p.reason) for p in evidence_problems(None, None)] == [
        (CloseItem.BEFORE_PHOTO, CloseReason.MISSING),
        (CloseItem.AFTER_PHOTO, CloseReason.MISSING),
    ]
    assert cost_problems(Decimal("0.00")) == [] and cost_problems(Decimal("9999999.99")) == []
    assert [p.reason for p in cost_problems(None)] == [CloseReason.MISSING]
    for bad in ("-0.01", "10000000.00", "1.005"):
        assert [p.reason for p in cost_problems(Decimal(bad))] == [CloseReason.OUT_OF_RANGE]


def test_close_request_errors_name_foreign_and_repeated_incidents():
    on_order, other = uuid4(), uuid4()
    request = CloseRequest(
        repair_costs=[RepairCostIn(incident_id=on_order), RepairCostIn(incident_id=other), RepairCostIn(incident_id=on_order)]
    )
    errors = close_request_errors(request, [on_order])
    assert [(e.field, "more than one" in e.message) for e in errors] == [
        ("repair_costs[0].incident_id", True),
        ("repair_costs[1].incident_id", False),
    ]


def test_planned_closure_names_each_failing_field():
    with pytest.raises(PlannedClosureRejected) as rejected:
        validate_planned_closure(PlannedClosureIn())
    assert [e.field for e in rejected.value.errors] == ["road_segment_id", "starts_at", "ends_at"]
    with pytest.raises(PlannedClosureRejected) as rejected:
        validate_planned_closure(PlannedClosureIn(road_segment_id="R1", starts_at=START, ends_at=START))
    assert [(e.field, e.message) for e in rejected.value.errors] == [
        ("ends_at", "The end time must be later than the start time")
    ]
    closure = validate_planned_closure(
        PlannedClosureIn(road_segment_id="R1", starts_at=START, ends_at=START + timedelta(seconds=1))
    )
    assert (closure.road_segment_id, closure.ends_at - closure.starts_at) == ("R1", timedelta(seconds=1))


# --- Database fixtures --------------------------------------------------------------------------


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
def order_events() -> InMemoryWorkOrderEventBus:
    return InMemoryWorkOrderEventBus()


@pytest.fixture
def created() -> list[UUID]:
    return []


@pytest.fixture
def closing(
    factory: sessionmaker[Session],
    access: AccessControl,
    bus: InMemoryStatusChangeBus,
    order_events: InMemoryWorkOrderEventBus,
    created: list[UUID],
) -> WorkOrderClosingService:
    return WorkOrderClosingService(
        factory,
        access,
        photos=InMemoryPhotoStore(),
        publisher=bus,
        work_order_events=order_events,
        on_incident_created=created.append,
    )


@pytest.fixture
def db(db_connection: Connection) -> Connection:
    for authority in ("JRA", "CPT"):
        db_connection.execute(
            text("INSERT INTO authority (id, name, authority_type) VALUES (:id, :id, 'metro road agency')"),
            {"id": authority},
        )
        db_connection.execute(
            text(
                "INSERT INTO road_segment (id, owner_authority_id, geometry) VALUES"
                " (:id, :owner, ST_SetSRID(ST_MakeLine(ST_MakePoint(28.0, -26.2), ST_MakePoint(28.2, -26.2)), 4326))"
            ),
            {"id": f"R-{authority}", "owner": authority},
        )
    return db_connection


def incident(db: Connection, *, north_m: float = 0.0, severity: str = "High") -> UUID:
    new_id = uuid4()
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, authority_id, road_segment_id, created_at,"
            " updated_at, verified_at, assigned_at)"
            " VALUES (:id, 'assigned', :severity, ST_SetSRID(ST_MakePoint(:x, :y), 4326), 'JRA', 'R-JRA',"
            " :at, :at, :at, :at)"
        ),
        {"id": new_id, "severity": severity, "x": POINT[0], "y": POINT[1] + north_m / M_PER_DEG_LAT, "at": START},
    )
    return new_id


def contractor(db: Connection) -> UUID:
    new_id = uuid4()
    db.execute(
        text("INSERT INTO contractor (id, name, is_in_house, authority_id) VALUES (:id, :name, false, NULL)"),
        {"id": new_id, "name": f"Crew {new_id.hex[:6]}"},
    )
    db.execute(
        text(
            "INSERT INTO contractor_accreditation (contractor_id, reference, accredited_on, expires_on)"
            " VALUES (:id, :ref, :start, :end)"
        ),
        {"id": new_id, "ref": f"CIDB-{new_id.hex[:6]}", "start": date(2025, 6, 1), "end": date(2027, 5, 31)},
    )
    return new_id


@pytest.fixture
def make_order(
    db: Connection, factory: sessionmaker[Session], access: AccessControl
) -> Callable[..., tuple[WorkOrder, UUID]]:
    def make(*incidents: UUID) -> tuple[WorkOrder, UUID]:
        acme = contractor(db)
        order = WorkOrderService(factory, access).create_work_order(
            JRA_MANAGER, WorkOrderRequest(incident_ids=list(incidents), contractor_id=acme)
        )
        return order, acme

    return make


def crew_of(contractor_id: UUID) -> Any:
    return principal_for(f"crew-{contractor_id.hex[:6]}", [RoleBinding(Role.CONTRACTOR, contractor_id=contractor_id)], mfa=True)


def count(db: Connection, sql: str, **params: Any) -> int:
    return db.execute(text(sql), params).scalar_one()


def audit_rows(db: Connection, record_type: str, record_id: object) -> list[tuple[str, Any, Any]]:
    return [
        tuple(r)
        for r in db.execute(
            text(
                "SELECT actor, action_type, new_value FROM audit_log"
                " WHERE record_type = :type AND record_id = :id ORDER BY id"
            ),
            {"type": record_type, "id": str(record_id)},
        )
    ]


def cost_request(pairs: list[tuple[UUID, str | None]]) -> CloseRequest:
    return CloseRequest(
        repair_costs=[RepairCostIn(incident_id=i, repair_cost=None if c is None else Decimal(c)) for i, c in pairs]
    )


# --- Repair records -----------------------------------------------------------------------------


def test_repair_record_is_stored_replaced_and_audited(
    closing: WorkOrderClosingService, db: Connection, make_order: Callable[..., tuple[WorkOrder, UUID]]
):
    target = incident(db)
    order, acme = make_order(target)
    crew = crew_of(acme)
    stored = closing.record_repair(crew, order.work_order_id, target, record_body())
    assert (stored.repair_method, stored.area_m2, stored.synced_by, stored.evidence_problems) == (
        RepairMethod.HOT_MIX_PATCH, Decimal("1.50"), crew.subject, ()
    )
    assert stored.before_photo is not None and stored.before_photo.distance_m < 1
    assert stored.after_photo is not None and 4 < stored.after_photo.distance_m < 6
    assert [m.name for m in stored.materials] == ["Hot-mix asphalt", "Tack coat"]
    assert len(closing.photos.keys()) == 2  # type: ignore[attr-defined]
    record_id = f"{order.work_order_id}:{target}"
    assert [a for _, a, _ in audit_rows(db, "repair_record", record_id)] == ["create"]

    # A retried sync of the same record changes nothing.
    assert closing.record_repair(crew, order.work_order_id, target, record_body()) == stored
    assert len(audit_rows(db, "repair_record", record_id)) == 1

    # A later record replaces it; evidence problems are reported for the crew on site.
    replaced = closing.record_repair(
        JRA_MANAGER, order.work_order_id, target, record_body(after_photo=photo(north_m=40), area_m2="2.00")
    )
    assert replaced.area_m2 == Decimal("2.00")
    assert [(p.item, p.reason) for p in replaced.evidence_problems] == [(CloseItem.AFTER_PHOTO, CloseReason.TOO_FAR)]
    assert [a for _, a, _ in audit_rows(db, "repair_record", record_id)] == ["create", "change"]
    assert closing.repair_records(JRA_MANAGER, order.work_order_id) == [replaced]

    # A rejected record (unapproved method) leaves the stored one unchanged.
    with pytest.raises(RepairRecordRejected) as rejected:
        closing.record_repair(crew, order.work_order_id, target, record_body(repair_method="tar and gravel"))
    assert [e.field for e in rejected.value.errors] == ["repair_method"]
    assert closing.repair_records(crew, order.work_order_id) == [replaced]
    assert len(audit_rows(db, "repair_record", record_id)) == 2


def test_repair_record_access_and_lookup_errors(
    closing: WorkOrderClosingService, db: Connection, make_order: Callable[..., tuple[WorkOrder, UUID]]
):
    target = incident(db)
    order, _ = make_order(target)
    other_crew = crew_of(contractor(db))
    with pytest.raises(AccessDenied):
        closing.record_repair(other_crew, order.work_order_id, target, record_body())
    with pytest.raises(AccessDenied):
        closing.record_repair(CPT_MANAGER, order.work_order_id, target, record_body())
    with pytest.raises(WorkOrderNotFound):
        closing.record_repair(JRA_MANAGER, uuid4(), target, record_body())
    with pytest.raises(IncidentNotOnWorkOrder):
        closing.record_repair(JRA_MANAGER, order.work_order_id, uuid4(), record_body())
    assert count(db, "SELECT count(*) FROM repair_record") == 0
    assert count(
        db, "SELECT count(*) FROM audit_log WHERE action_type = 'rejected attempt' AND record_type = 'work_order'"
    ) == 2


# --- Closing ------------------------------------------------------------------------------------


def test_close_names_each_failing_incident_and_keeps_the_work_order_open(
    closing: WorkOrderClosingService,
    db: Connection,
    make_order: Callable[..., tuple[WorkOrder, UUID]],
    bus: InMemoryStatusChangeBus,
    order_events: InMemoryWorkOrderEventBus,
):
    no_record, far, bad_cost, ok = incident(db), incident(db, north_m=10), incident(db, north_m=20), incident(db, north_m=30)
    order, acme = make_order(no_record, far, bad_cost, ok)
    crew = crew_of(acme)
    closing.record_repair(
        crew,
        order.work_order_id,
        far,
        record_body(before_photo=photo(north_m=45, taken="2026:06:01 08:50:00"), after_photo=photo(north_m=10)),
    )
    closing.record_repair(crew, order.work_order_id, bad_cost, record_body(before_photo=photo(north_m=20), after_photo=None))
    closing.record_repair(
        crew,
        order.work_order_id,
        ok,
        record_body(before_photo=photo(north_m=30), after_photo=photo(north_m=31, taken="2026:06:01 08:40:00")),
    )
    audit_before = count(db, "SELECT count(*) FROM audit_log")
    stranger = uuid4()
    with pytest.raises(WorkOrderCloseRejected) as rejected:
        closing.close_work_order(
            crew,
            order.work_order_id,
            cost_request([(far, "100.00"), (bad_cost, "10000000.00"), (ok, "250.50"), (stranger, "1.00")]),
        )
    assert [e.field for e in rejected.value.errors] == ["repair_costs[3].incident_id"]
    problems = {f.incident_id: [(p.item, p.reason) for p in f.problems] for f in rejected.value.failures}
    assert problems == {
        no_record: [
            (CloseItem.REPAIR_RECORD, CloseReason.MISSING),
            (CloseItem.BEFORE_PHOTO, CloseReason.MISSING),
            (CloseItem.AFTER_PHOTO, CloseReason.MISSING),
            (CloseItem.REPAIR_COST, CloseReason.MISSING),
        ],
        far: [(CloseItem.BEFORE_PHOTO, CloseReason.TOO_FAR), (CloseItem.AFTER_PHOTO, CloseReason.OUT_OF_ORDER)],
        bad_cost: [(CloseItem.AFTER_PHOTO, CloseReason.MISSING), (CloseItem.REPAIR_COST, CloseReason.OUT_OF_RANGE)],
    }
    assert count(db, "SELECT count(*) FROM work_order WHERE status = 'open'") == 1
    assert count(db, "SELECT count(*) FROM incident WHERE status = 'scheduled'") == 4
    assert count(db, "SELECT count(*) FROM work_order_line WHERE repair_cost IS NOT NULL") == 0
    assert count(db, "SELECT count(*) FROM audit_log") == audit_before
    assert [e.new_status for e in bus.events] == [] and order_events.events == ()


def test_close_repairs_incidents_creates_cold_mix_follow_up_and_publishes_events(
    closing: WorkOrderClosingService,
    db: Connection,
    make_order: Callable[..., tuple[WorkOrder, UUID]],
    bus: InMemoryStatusChangeBus,
    order_events: InMemoryWorkOrderEventBus,
    created: list[UUID],
):
    permanent, cold_mix = incident(db), incident(db, north_m=20, severity="Critical")
    order, acme = make_order(permanent, cold_mix)
    crew = crew_of(acme)
    closing.record_repair(crew, order.work_order_id, permanent, record_body())
    closing.record_repair(
        crew,
        order.work_order_id,
        cold_mix,
        record_body(
            repair_method=RepairMethod.TEMPORARY_COLD_MIX.value,
            area_m2="0.75",
            before_photo=photo(north_m=20),
            after_photo=photo(north_m=21, taken="2026:06:01 08:40:00"),
        ),
    )
    closure = closing.record_planned_closure(
        crew,
        order.work_order_id,
        PlannedClosureIn(road_segment_id="R-JRA", starts_at=START, ends_at=START + timedelta(hours=4)),
    )
    result = closing.close_work_order(
        crew, order.work_order_id, cost_request([(cold_mix, "0.00"), (permanent, "9999999.99")])
    )

    closed = result.work_order
    assert (closed.status, closed.closed_at, closed.closed_by) == (WorkOrderStatus.CLOSED, START, crew.subject)
    lines = {line.incident_id: line for line in result.lines}
    assert lines[permanent].follow_up_incident_id is None
    follow_up = lines[cold_mix].follow_up_incident_id
    assert follow_up is not None and created == [follow_up]
    assert dict(
        db.execute(text("SELECT incident_id, repair_cost FROM work_order_line WHERE work_order_id = :id"),
                   {"id": order.work_order_id}).all()
    ) == {permanent: Decimal("9999999.99"), cold_mix: Decimal("0.00")}
    assert dict(db.execute(text("SELECT id, status FROM incident WHERE id IN (:a, :b)"),
                           {"a": permanent, "b": cold_mix}).all()) == {permanent: "repaired", cold_mix: "repaired"}

    # Follow-up Incident (10.6): same GPS location, Severity, Authority; linked to the original.
    row = db.execute(
        text(
            "SELECT f.status, f.severity, f.authority_id, f.follow_up_of_incident_id, f.verified_at, f.assigned_at,"
            " f.config_snapshot IS NOT NULL AS snapshot, f.geo_boundary_version, ST_Equals(f.location, o.location) AS same"
            " FROM incident f JOIN incident o ON o.id = f.follow_up_of_incident_id WHERE f.id = :id"
        ),
        {"id": follow_up},
    ).one()
    assert tuple(row) == ("assigned", "Critical", "JRA", cold_mix, START, START, True, None, True)
    assert db.execute(
        text("SELECT method, authority_id FROM incident_assignment WHERE incident_id = :id"), {"id": follow_up}
    ).one() == ("cold-mix follow-up", "JRA")
    [(actor, action, value)] = audit_rows(db, "incident", follow_up)
    assert (actor, action, value["follow_up_of_incident_id"]) == ("work_order_service", "create", str(cold_mix))

    # Audit: Work_Order and each Incident.
    order_entry = audit_rows(db, "work_order", order.work_order_id)[-1]
    assert order_entry[1] == "change" and order_entry[2]["status"] == "closed"
    assert order_entry[2]["follow_up_incident_ids"] == [str(follow_up)]
    repaired_entry = audit_rows(db, "incident", cold_mix)[-1][2]
    assert (repaired_entry["status"], repaired_entry["cause"], repaired_entry["follow_up_incident_id"]) == (
        "repaired", "work order closed", str(follow_up)
    )

    # Events: one "repaired" per Incident, then the Work_Order-closed event.
    repaired = [e for e in bus.events if e.cause is StatusChangeCause.WORK_ORDER_CLOSED]
    assert [(e.incident_id, e.previous_status, e.new_status, e.work_order_id) for e in repaired] == [
        (permanent, IncidentStatus.SCHEDULED, IncidentStatus.REPAIRED, order.work_order_id),
        (cold_mix, IncidentStatus.SCHEDULED, IncidentStatus.REPAIRED, order.work_order_id),
    ]
    recorded, closed_event = order_events.events
    assert isinstance(recorded, PlannedClosureRecorded) and recorded.closure_id == closure.closure_id
    assert isinstance(closed_event, WorkOrderClosed)
    assert (closed_event.authority_id, closed_event.contractor_id, closed_event.closed_at) == ("JRA", acme, START)
    assert closed_event.planned_closure_ids == (closure.closure_id,)
    assert closed_event.total_cost == Decimal("9999999.99")
    message = closed_event.to_message()
    assert [(line["incident_id"], line["severity"], line["area_m2"], line["repair_cost"], line["repair_method"])
            for line in message["lines"]] == [
        (str(permanent), "High", "1.50", "9999999.99", "hot-mix asphalt patch"),
        (str(cold_mix), "Critical", "0.75", "0.00", "temporary cold-mix patch"),
    ]

    # A closed Work_Order refuses further changes.
    with pytest.raises(WorkOrderNotOpen):
        closing.close_work_order(crew, order.work_order_id, cost_request([(permanent, "1.00"), (cold_mix, "1.00")]))
    with pytest.raises(WorkOrderNotOpen):
        closing.record_repair(crew, order.work_order_id, permanent, record_body(area_m2="3.00"))
    with pytest.raises(WorkOrderNotOpen):
        closing.record_planned_closure(
            crew, order.work_order_id,
            PlannedClosureIn(road_segment_id="R-JRA", starts_at=START, ends_at=START + timedelta(hours=1)),
        )


# --- Planned closures ---------------------------------------------------------------------------


def test_planned_closure_checks_the_road_segment_and_records_nothing_when_refused(
    closing: WorkOrderClosingService,
    db: Connection,
    make_order: Callable[..., tuple[WorkOrder, UUID]],
    order_events: InMemoryWorkOrderEventBus,
):
    order, _ = make_order(incident(db))
    window = {"starts_at": START, "ends_at": START + timedelta(hours=2)}
    with pytest.raises(PlannedClosureRejected) as unknown:
        closing.record_planned_closure(JRA_MANAGER, order.work_order_id, PlannedClosureIn(road_segment_id="R-X", **window))
    assert [e.field for e in unknown.value.errors] == ["road_segment_id"]
    with pytest.raises(PlannedClosureRejected) as foreign:
        closing.record_planned_closure(JRA_MANAGER, order.work_order_id, PlannedClosureIn(road_segment_id="R-CPT", **window))
    assert "not owned by the Work_Order's Authority" in foreign.value.errors[0].message
    with pytest.raises(PlannedClosureRejected):
        closing.record_planned_closure(
            JRA_MANAGER, order.work_order_id, PlannedClosureIn(road_segment_id="R-JRA", starts_at=START, ends_at=START)
        )
    with pytest.raises(AccessDenied):
        closing.record_planned_closure(CPT_MANAGER, order.work_order_id, PlannedClosureIn(road_segment_id="R-JRA", **window))
    assert count(db, "SELECT count(*) FROM planned_closure") == 0 and order_events.events == ()

    closure = closing.record_planned_closure(
        JRA_MANAGER, order.work_order_id, PlannedClosureIn(road_segment_id="R-JRA", **window)
    )
    assert (closure.road_segment_id, closure.starts_at, closure.ends_at, closure.recorded_by) == (
        "R-JRA", START, START + timedelta(hours=2), "rm-JRA"
    )
    [(_, action, value)] = audit_rows(db, "planned_closure", closure.closure_id)
    assert (action, value["road_segment_id"], value["work_order_id"]) == ("create", "R-JRA", str(order.work_order_id))
    [event] = order_events.events
    assert isinstance(event, PlannedClosureRecorded)
    assert event.to_message()["ends_at"] == (START + timedelta(hours=2)).isoformat()


# --- API ----------------------------------------------------------------------------------------


def test_api_status_codes(
    db: Connection,
    factory: sessionmaker[Session],
    access: AccessControl,
    closing: WorkOrderClosingService,
    make_order: Callable[..., tuple[WorkOrder, UUID]],
):
    target = incident(db)
    order, acme = make_order(target)
    principal = {"current": crew_of(acme)}
    app = FastAPI()
    app.include_router(
        create_work_order_router(
            WorkOrderService(factory, access), current_principal=lambda: principal["current"], closing=closing
        )
    )
    client = TestClient(app)
    base = f"/work-orders/{order.work_order_id}"

    bad = client.put(f"{base}/incidents/{target}/repair-record", json=record_body(repair_method="tar and gravel"))
    assert bad.status_code == 422
    assert [e["field"] for e in bad.json()["detail"]["errors"]] == ["repair_method"]
    assert client.put(f"{base}/incidents/{uuid4()}/repair-record", json=record_body()).status_code == 404
    synced = client.put(f"{base}/incidents/{target}/repair-record", json=record_body())
    assert synced.status_code == 200 and synced.json()["evidence_problems"] == []
    assert [r["incident_id"] for r in client.get(f"{base}/repair-records").json()] == [str(target)]

    closure = client.post(f"{base}/planned-closures", json={"road_segment_id": "R-JRA"})
    assert closure.status_code == 422
    assert [e["field"] for e in closure.json()["detail"]["errors"]] == ["starts_at", "ends_at"]
    window = {"road_segment_id": "R-JRA", "starts_at": START.isoformat(), "ends_at": (START + timedelta(hours=1)).isoformat()}
    assert client.post(f"{base}/planned-closures", json=window).status_code == 201

    missing = client.post(f"{base}/close", json={"repair_costs": []})
    assert missing.status_code == 422
    assert missing.json()["detail"]["failures"][0]["problems"][0]["item"] == "repair cost"
    done = client.post(f"{base}/close", json={"repair_costs": [{"incident_id": str(target), "repair_cost": "812.40"}]})
    assert done.status_code == 200
    assert (done.json()["work_order"]["status"], done.json()["lines"][0]["repair_cost"]) == ("closed", "812.40")
    assert client.post(f"{base}/close", json={"repair_costs": []}).status_code == 409
    assert client.post(f"/work-orders/{uuid4()}/close", json={"repair_costs": []}).status_code == 404
    principal["current"] = CPT_MANAGER
    assert client.get(f"{base}/repair-records").status_code == 403
