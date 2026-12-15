"""QA_Service: inspection selection, results, independence, overdue, warranty rework and audits
(Requirements 11.1-11.8, 23.4).

The first tests are pure; the rest run on PostGIS with Authority ``JRA``. Work_Orders are
created and closed through the real Work_Order_Service. The clock starts on Monday
2026-06-01 09:00 SAST; Incidents lie at ``POINT`` unless moved north.
"""

from __future__ import annotations

import base64
import io
import random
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
from roadfix_common.domain import (
    IncidentStatus,
    InspectionResult,
    InspectionSelection,
    InspectionStatus,
    RepairMethod,
    Role,
    Severity,
)
from roadfix_common.events import InMemoryStatusChangeBus, StatusChangeCause
from roadfix_common.work_order_events import InMemoryWorkOrderEventBus
from roadfix_qa import (
    AllRepairAudits,
    FailureRateGrouping,
    InMemoryQANotifier,
    InMemoryRepairAuditRequester,
    InspectionAlreadyRecorded,
    InspectionNotFound,
    InspectionResultRejected,
    InspectorNotIndependent,
    QAService,
    RandomSampler,
    WarrantyService,
    add_months,
    create_qa_router,
    failure_rate_pct,
    inspection_due_at,
    inspection_selection,
    validate_inspection_result,
)
from roadfix_common.working_days import WorkingDayCalendar
from roadfix_reporting.photos import InMemoryPhotoStore
from roadfix_work_orders.close import (
    CloseReason,
    CloseRequest,
    RepairCostIn,
    WorkOrderCloseRejected,
    WorkOrderClosingService,
)
from roadfix_work_orders.service import (
    WorkOrder,
    WorkOrderFailureReason,
    WorkOrderRejected,
    WorkOrderRequest,
    WorkOrderService,
)
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
POINT = (28.1, -26.2)  # (longitude, latitude)
M_PER_DEG_LAT = 111_320.0
SEED = 2026
JRA_MANAGER = principal_for("rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
CPT_MANAGER = principal_for("rm-CPT", [RoleBinding(Role.ROADS_MANAGER, authority_id="CPT")], mfa=True)
INSPECTOR = principal_for("inspector-1", [RoleBinding(Role.INSPECTOR)], mfa=True)


# --- Photos -------------------------------------------------------------------------------------


def _dms(value: float) -> tuple[float, float, float]:
    total = round(abs(value) * 3600, 4)
    degrees, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return float(degrees), float(minutes), round(seconds, 4)


def photo(*, north_m: float = 0.0, taken: str = "2026:06:01 08:10:00", gps: bool = True) -> dict[str, str]:
    """An in-app camera JPEG with EXIF GPS location and capture time, base64-encoded."""
    exif = Image.Exif()
    if gps:
        latitude = POINT[1] + north_m / M_PER_DEG_LAT
        exif[Base.GPSInfo] = {
            GPS.GPSLatitudeRef: "S",
            GPS.GPSLatitude: _dms(latitude),
            GPS.GPSLongitudeRef: "E",
            GPS.GPSLongitude: _dms(POINT[0]),
        }
    exif[Base.ExifOffset] = {Base.DateTimeOriginal: taken, Base.OffsetTimeOriginal: "+02:00"}
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), (90, 90, 90)).save(buffer, "JPEG", exif=exif.tobytes())
    return {"content_type": "image/jpeg", "data": base64.b64encode(buffer.getvalue()).decode("ascii")}


def repair_body(north_m: float = 0.0) -> dict[str, Any]:
    return {
        "arrived_at": "2026-06-01T08:00:00+02:00",
        "repair_method": RepairMethod.HOT_MIX_PATCH.value,
        "materials": [{"name": "Hot-mix asphalt"}],
        "area_m2": "1.50",
        "crew": ["T. Mokoena"],
        "before_photo": photo(north_m=north_m, taken="2026:06:01 08:05:00"),
        "after_photo": photo(north_m=north_m, taken="2026:06:01 08:40:00"),
    }


# --- Pure rules ---------------------------------------------------------------------------------


def test_selection_inspects_high_critical_and_unknown_and_samples_the_rest():
    sampler = RandomSampler(random.Random(SEED))
    for severity in (Severity.HIGH, Severity.CRITICAL):
        assert inspection_selection(severity, Decimal(0), sampler) is InspectionSelection.HIGH_OR_CRITICAL
    assert inspection_selection(None, Decimal(0), sampler) is InspectionSelection.SEVERITY_UNKNOWN
    assert all(inspection_selection(Severity.LOW, Decimal(0), sampler) is None for _ in range(200))
    assert all(
        inspection_selection(Severity.MEDIUM, Decimal(100), sampler) is InspectionSelection.SAMPLED for _ in range(200)
    )
    draws = [sampler.draw(Decimal(10)) for _ in range(5000)]
    assert abs(sum(draws) / len(draws) - 0.10) < 0.03
    with pytest.raises(ValueError):
        sampler.draw(Decimal("100.01"))


def test_warranty_dates_overdue_deadline_and_failure_rate():
    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert add_months(date(2027, 12, 31), 2) == date(2028, 2, 29)
    assert add_months(date(2026, 6, 1), 12) == date(2027, 6, 1)
    # Closed on Friday 12 June 2026; Tuesday 16 June (Youth Day) is not a working day.
    closed = datetime(2026, 6, 12, 10, 0, tzinfo=SAST)
    assert inspection_due_at(closed, WorkingDayCalendar()) == datetime(2026, 6, 29, 10, 0, tzinfo=SAST)
    assert failure_rate_pct(1, 3) == Decimal("33.3")
    assert failure_rate_pct(2, 3) == Decimal("66.7")
    assert failure_rate_pct(0, 4) == Decimal("0.0") and failure_rate_pct(0, 0) is None


def test_failed_result_needs_reason_and_in_app_photo():
    with pytest.raises(InspectionResultRejected) as rejected:
        validate_inspection_result({"result": "fail", "failure_reason": "  "})
    assert [e.field for e in rejected.value.errors] == ["failure_reason", "photos"]
    with pytest.raises(InspectionResultRejected) as no_gps:
        validate_inspection_result({"result": "fail", "failure_reason": "Edges ravelling", "photos": [photo(gps=False)]})
    assert [e.field for e in no_gps.value.errors] == ["photos[0]"]
    with pytest.raises(InspectionResultRejected):
        validate_inspection_result({"result": "pass", "failure_reason": "n/a"})
    failed = validate_inspection_result({"result": "fail", "failure_reason": "Edges ravelling", "photos": [photo()]})
    assert (failed.result, failed.failure_reason, len(failed.photos)) == (InspectionResult.FAIL, "Edges ravelling", 1)
    assert validate_inspection_result({"result": "pass"}).photos == ()


# --- Database fixtures --------------------------------------------------------------------------


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def access(factory: sessionmaker[Session], clock: ManualClock) -> AccessControl:
    return AccessControl(factory, AuditLog(clock))


@pytest.fixture
def bus() -> InMemoryStatusChangeBus:
    return InMemoryStatusChangeBus()


@pytest.fixture
def order_events() -> InMemoryWorkOrderEventBus:
    return InMemoryWorkOrderEventBus()


@pytest.fixture
def notifier() -> InMemoryQANotifier:
    return InMemoryQANotifier()


@pytest.fixture
def qa(
    factory: sessionmaker[Session],
    access: AccessControl,
    bus: InMemoryStatusChangeBus,
    order_events: InMemoryWorkOrderEventBus,
    notifier: InMemoryQANotifier,
) -> QAService:
    service = QAService(
        factory,
        access,
        sampler=RandomSampler(random.Random(SEED)),
        photos=InMemoryPhotoStore(),
        publisher=bus,
        notifier=notifier,
    )
    order_events.subscribe(service.on_work_order_closed)
    return service


@pytest.fixture
def requester() -> InMemoryRepairAuditRequester:
    return InMemoryRepairAuditRequester()


@pytest.fixture
def warranty(
    factory: sessionmaker[Session], access: AccessControl, requester: InMemoryRepairAuditRequester
) -> WarrantyService:
    return WarrantyService(factory, access, audit_selector=AllRepairAudits(), audit_requester=requester)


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


def incident(db: Connection, *, north_m: float = 0.0, severity: str | None = "High", status: str = "assigned") -> UUID:
    new_id = uuid4()
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, authority_id, road_segment_id, created_at,"
            " updated_at, verified_at, assigned_at)"
            " VALUES (:id, :status, :severity, ST_SetSRID(ST_MakePoint(:x, :y), 4326), 'JRA', 'R-JRA',"
            " :at, :at, :at, :at)"
        ),
        {
            "id": new_id,
            "status": status,
            "severity": severity,
            "x": POINT[0],
            "y": POINT[1] + north_m / M_PER_DEG_LAT,
            "at": START,
        },
    )
    return new_id


def new_incident(db: Connection, clock: ManualClock, *, north_m: float = 0.0) -> UUID:
    """A Dedup-style new Incident (``received``, no Authority) created now."""
    new_id = uuid4()
    db.execute(
        text(
            "INSERT INTO incident (id, status, location, created_at, updated_at)"
            " VALUES (:id, 'received', ST_SetSRID(ST_MakePoint(:x, :y), 4326), :at, :at)"
        ),
        {"id": new_id, "x": POINT[0], "y": POINT[1] + north_m / M_PER_DEG_LAT, "at": clock.now()},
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
        {"id": new_id, "ref": f"CIDB-{new_id.hex[:6]}", "start": date(2025, 6, 1), "end": date(2030, 5, 31)},
    )
    return new_id


@pytest.fixture
def closing(
    factory: sessionmaker[Session],
    access: AccessControl,
    bus: InMemoryStatusChangeBus,
    order_events: InMemoryWorkOrderEventBus,
) -> WorkOrderClosingService:
    return WorkOrderClosingService(
        factory, access, photos=InMemoryPhotoStore(), publisher=bus, work_order_events=order_events
    )


Repair = Callable[..., tuple[WorkOrder, UUID]]


@pytest.fixture
def repair(
    db: Connection, factory: sessionmaker[Session], access: AccessControl, closing: WorkOrderClosingService
) -> Repair:
    """Put Incidents on a Work_Order, record their repairs and close it (each at ``cost``)."""

    def make(*incidents: UUID, assignee: UUID | None = None, cost: str = "500.00", north_m: float = 0.0):
        crew = assignee or contractor(db)
        order = WorkOrderService(factory, access).create_work_order(
            JRA_MANAGER, WorkOrderRequest(incident_ids=list(incidents), contractor_id=crew)
        )
        for incident_id in incidents:
            closing.record_repair(JRA_MANAGER, order.work_order_id, incident_id, repair_body(north_m))
        closing.close_work_order(
            JRA_MANAGER,
            order.work_order_id,
            CloseRequest(repair_costs=[RepairCostIn(incident_id=i, repair_cost=Decimal(cost)) for i in incidents]),
        )
        return order, crew

    return make


def status_of(db: Connection, incident_id: UUID) -> str:
    return db.execute(text("SELECT status FROM incident WHERE id = :id"), {"id": incident_id}).scalar_one()


def count(db: Connection, sql: str, **params: Any) -> int:
    return db.execute(text(sql), params).scalar_one()


def audit_rows(db: Connection, record_type: str, record_id: object) -> list[tuple[str, str, Any]]:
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


# --- Work_Order closure (11.1, 11.2) ------------------------------------------------------------


def test_closure_selects_high_and_critical_samples_low_and_medium_and_closes_the_rest(
    qa: QAService, db: Connection, repair: Repair, bus: InMemoryStatusChangeBus
):
    high, critical = incident(db, severity="High"), incident(db, severity="Critical")
    others = [incident(db, severity=s) for s in ("Low", "Medium", "Low", "Medium", "Low", "Medium")]
    order, crew = repair(high, critical, *others)

    # The Low and Medium draws are made in Work_Order order at the default 10 % rate.
    replay = RandomSampler(random.Random(SEED))
    sampled = {i for i in others if replay.draw(Decimal(10))}
    selected = {high, critical} | sampled
    rows = db.execute(
        text("SELECT incident_id, selection, status, contractor_id, due_at FROM inspection WHERE work_order_id = :id"),
        {"id": order.work_order_id},
    ).all()
    assert {r.incident_id for r in rows} == selected
    assert {r.incident_id: r.selection for r in rows if r.incident_id in (high, critical)} == {
        high: "High or Critical",
        critical: "High or Critical",
    }
    assert all(r.status == "pending" and r.contractor_id == crew for r in rows)
    # 10 working days after Monday 1 June 2026 09:00 is Monday 15 June 09:00.
    assert {r.due_at for r in rows} == {datetime(2026, 6, 15, 9, 0, tzinfo=SAST)}

    closed = [i for i in others if i not in sampled]
    assert {i: status_of(db, i) for i in selected} == {i: "repaired" for i in selected}
    assert {i: status_of(db, i) for i in closed} == {i: "closed" for i in closed}
    warranties = db.execute(
        text("SELECT incident_id, start_cause, starts_on, expires_on, period_months FROM warranty"
             " WHERE work_order_id = :id"),
        {"id": order.work_order_id},
    ).all()
    assert {w.incident_id for w in warranties} == set(closed)
    assert {(w.start_cause, w.starts_on, w.expires_on, w.period_months) for w in warranties} <= {
        ("closed without inspection", date(2026, 6, 1), date(2027, 6, 1), 12)
    }
    events = [e for e in bus.events if e.cause is StatusChangeCause.CLOSED_WITHOUT_INSPECTION]
    assert [(e.incident_id, e.previous_status, e.new_status) for e in events] == [
        (i, IncidentStatus.REPAIRED, IncidentStatus.CLOSED) for i in closed
    ]
    [(actor, action, value)] = audit_rows(db, "qa_work_order", order.work_order_id)
    assert (actor, action, value["inspection_sample_rate_pct"]) == ("qa_service", "create", 10.0)

    # Processing again, from a redelivered event or the sweep, changes nothing.
    assert qa.process_work_order(order.work_order_id) is None
    assert qa.process_closed_work_orders().processed == 0
    assert count(db, "SELECT count(*) FROM inspection") == len(selected)


def test_sweep_processes_a_closed_work_order_whose_event_was_lost(
    factory: sessionmaker[Session], access: AccessControl, db: Connection, repair: Repair
):
    order, _ = repair(incident(db, severity="Critical"))  # no QA subscriber: the event is lost
    assert count(db, "SELECT count(*) FROM qa_work_order") == 0
    qa = QAService(factory, access, sampler=RandomSampler(random.Random(SEED)))
    assert qa.process_closed_work_orders().processed == 1
    assert count(db, "SELECT count(*) FROM inspection WHERE work_order_id = :id", id=order.work_order_id) == 1


# --- Inspection results (11.3-11.5) -------------------------------------------------------------


def test_inspector_independence_is_checked_against_role_bindings_and_repair_records(
    qa: QAService, db: Connection, repair: Repair
):
    target = incident(db)
    _, crew = repair(target)
    crew_inspector = principal_for(
        "crew-insp", [RoleBinding(Role.CONTRACTOR, contractor_id=crew), RoleBinding(Role.INSPECTOR)], mfa=True
    )
    with pytest.raises(InspectorNotIndependent) as refused:
        qa.record_inspection(crew_inspector, target, {"result": "pass"})
    assert "not independent of the repair" in str(refused.value)

    # Bound to the Contractor in user_role_binding, though the token only carries the Inspector role.
    user_id = db.execute(text("INSERT INTO app_user (subject) VALUES ('insp-db') RETURNING id")).scalar_one()
    db.execute(
        text("INSERT INTO user_role_binding (user_id, role, contractor_id) VALUES (:u, 'contractor', :c)"),
        {"u": user_id, "c": crew},
    )
    db_member = principal_for("insp-db", [RoleBinding(Role.INSPECTOR)], user_id=user_id, mfa=True)
    with pytest.raises(InspectorNotIndependent):
        qa.record_inspection(db_member, target, {"result": "pass"})

    # The user who synchronised the repair record worked on the repair.
    recorder = principal_for(
        "rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA"), RoleBinding(Role.INSPECTOR)], mfa=True
    )
    with pytest.raises(InspectorNotIndependent):
        qa.record_inspection(recorder, target, {"result": "fail", "failure_reason": "Cracked", "photos": [photo()]})

    assert status_of(db, target) == "repaired"
    assert count(db, "SELECT count(*) FROM inspection WHERE status = 'pending'") == 1
    refusals = db.execute(
        text("SELECT actor FROM audit_log WHERE record_type = 'inspection' AND action_type = 'rejected attempt'")
    ).scalars().all()
    assert refusals == ["crew-insp", "insp-db", "rm-JRA"]
    assert qa.photos.keys() == []  # type: ignore[attr-defined]

    with pytest.raises(AccessDenied):
        qa.record_inspection(JRA_MANAGER, target, {"result": "pass"})
    with pytest.raises(InspectionNotFound):
        qa.record_inspection(INSPECTOR, uuid4(), {"result": "pass"})


def test_pass_closes_and_starts_warranty_and_fail_reopens_for_rework_at_r0(
    qa: QAService,
    db: Connection,
    repair: Repair,
    clock: ManualClock,
    bus: InMemoryStatusChangeBus,
    factory: sessionmaker[Session],
    access: AccessControl,
    closing: WorkOrderClosingService,
):
    good, bad = incident(db), incident(db, north_m=10, severity="Critical")
    order, crew = repair(good, bad)
    clock.advance(timedelta(days=3))
    decided = clock.now()

    passed = qa.record_inspection(INSPECTOR, good, {"result": "pass"})
    assert (passed.inspection.status, passed.inspection.inspector, passed.inspection.result_at) == (
        InspectionStatus.PASSED, "inspector-1", decided
    )
    assert passed.incident_status is IncidentStatus.CLOSED and status_of(db, good) == "closed"
    assert passed.warranty is not None
    assert (passed.warranty.starts_on, passed.warranty.expires_on) == (date(2026, 6, 4), date(2027, 6, 4))
    [*_, (actor, _, entry)] = audit_rows(db, "inspection", passed.inspection.inspection_id)
    assert (actor, entry["result"], entry["inspector"], entry["result_date"]) == (
        "inspector-1", "pass", "inspector-1", "2026-06-04"
    )
    with pytest.raises(InspectionAlreadyRecorded):
        qa.record_inspection(INSPECTOR, good, {"result": "fail", "failure_reason": "Late", "photos": [photo()]})

    with pytest.raises(InspectionResultRejected):
        qa.record_inspection(INSPECTOR, bad, {"result": "fail"})
    failed = qa.record_inspection(
        INSPECTOR, bad, {"result": "fail", "failure_reason": "Patch has sunk 20 mm", "photos": [photo(north_m=10)]}
    )
    assert failed.incident_status is IncidentStatus.ASSIGNED and status_of(db, bad) == "assigned"
    assert (failed.rework_contractor_id, failed.rework_repair_cost) == (crew, Decimal("0.00"))
    assert failed.inspection.failure_reason == "Patch has sunk 20 mm"
    assert len(failed.inspection.failure_photo_keys) == 1
    assert qa.photos.keys() == list(failed.inspection.failure_photo_keys)  # type: ignore[attr-defined]
    rework = db.execute(
        text("SELECT cause, contractor_id, original_work_order_id, repair_cost FROM rework_assignment"
             " WHERE incident_id = :id"),
        {"id": bad},
    ).one()
    assert tuple(rework) == ("failed inspection", crew, order.work_order_id, Decimal("0.00"))
    causes = [(e.incident_id, e.cause, e.new_status) for e in bus.events if e.actor == "inspector-1"]
    assert causes == [
        (good, StatusChangeCause.INSPECTION_PASSED, IncidentStatus.CLOSED),
        (bad, StatusChangeCause.INSPECTION_FAILED, IncidentStatus.ASSIGNED),
    ]
    assert count(db, "SELECT count(*) FROM work_order WHERE id = :id AND status = 'closed'", id=order.work_order_id) == 1

    # The rework goes only to the original Contractor and only at R0.
    orders = WorkOrderService(factory, access)
    with pytest.raises(WorkOrderRejected) as other:
        orders.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=[bad], contractor_id=contractor(db)))
    assert other.value.failures[0].reasons == (WorkOrderFailureReason.REWORK_FOR_ORIGINAL_CONTRACTOR,)
    rework_order = orders.create_work_order(JRA_MANAGER, WorkOrderRequest(incident_ids=[bad], contractor_id=crew))
    closing.record_repair(JRA_MANAGER, rework_order.work_order_id, bad, repair_body(north_m=10))
    with pytest.raises(WorkOrderCloseRejected) as charged:
        closing.close_work_order(
            JRA_MANAGER,
            rework_order.work_order_id,
            CloseRequest(repair_costs=[RepairCostIn(incident_id=bad, repair_cost=Decimal("120.00"))]),
        )
    assert [p.reason for p in charged.value.failures[0].problems] == [CloseReason.REWORK_AT_R0]
    closing.close_work_order(
        JRA_MANAGER,
        rework_order.work_order_id,
        CloseRequest(repair_costs=[RepairCostIn(incident_id=bad, repair_cost=Decimal("0.00"))]),
    )
    # The QA_Service completed the rework and selected the Critical repair for inspection again.
    assert count(db, "SELECT count(*) FROM rework_assignment WHERE completed_work_order_id = :id",
                 id=rework_order.work_order_id) == 1
    assert count(db, "SELECT count(*) FROM inspection WHERE incident_id = :id AND status = 'pending'", id=bad) == 1


# --- Inspection overdue (11.6) ------------------------------------------------------------------


def test_inspection_overdue_after_10_working_days_marks_and_notifies_once(
    qa: QAService, db: Connection, repair: Repair, clock: ManualClock, notifier: InMemoryQANotifier
):
    target = incident(db)
    repair(target)
    due = datetime(2026, 6, 15, 9, 0, tzinfo=SAST)
    clock.set(due - timedelta(seconds=1))
    assert qa.mark_overdue_inspections().marked == 0
    assert qa.overdue_inspections(JRA_MANAGER, "JRA") == []

    clock.set(due)
    result = qa.mark_overdue_inspections()
    assert (result.marked, result.notified) == (1, 1)
    [notice] = notifier.notifications
    assert (notice.incident_id, notice.authority_id, notice.due_at) == (target, "JRA", due)
    [overdue] = qa.overdue_inspections(JRA_MANAGER, "JRA")
    assert (overdue.incident_id, overdue.overdue) == (target, True)
    with pytest.raises(AccessDenied):
        qa.overdue_inspections(CPT_MANAGER, "JRA")

    clock.advance(timedelta(days=1))
    assert (qa.mark_overdue_inspections().marked, len(notifier.notifications)) == (0, 1)

    # A result recorded later takes the Incident off the overdue list.
    qa.record_inspection(INSPECTOR, target, {"result": "pass"})
    assert qa.overdue_inspections(JRA_MANAGER, "JRA") == []


def test_refused_overdue_notification_is_retried(
    factory: sessionmaker[Session], access: AccessControl, db: Connection, repair: Repair, clock: ManualClock
):
    class Refusing(InMemoryQANotifier):
        refuse = True

        def notify(self, notification: Any) -> None:
            if self.refuse:
                raise ConnectionError("notification service down")
            super().notify(notification)

    notifier = Refusing()
    qa = QAService(factory, access, notifier=notifier)
    repair(incident(db))
    qa.process_closed_work_orders()
    clock.set(datetime(2026, 6, 15, 9, 0, tzinfo=SAST))
    assert (qa.mark_overdue_inspections().failed, notifier.notifications) == (1, [])
    notifier.refuse = False
    assert qa.deliver_overdue_notifications().notified == 1 and len(notifier.notifications) == 1


# --- Warranty rework linkage and failure rate (11.7, 11.8) --------------------------------------


def test_new_incident_near_repairs_under_warranty_links_to_the_most_recent_at_r0(
    qa: QAService, warranty: WarrantyService, db: Connection, repair: Repair, clock: ManualClock
):
    older, newer = incident(db), incident(db, north_m=6)
    _, first_crew = repair(older)
    qa.record_inspection(INSPECTOR, older, {"result": "pass"})  # warranty from 2026-06-01
    clock.advance(timedelta(days=2))
    newer_order, second_crew = repair(newer, north_m=6)
    qa.record_inspection(INSPECTOR, newer, {"result": "pass"})  # warranty from 2026-06-03

    clock.advance(timedelta(days=30))
    claim = new_incident(db, clock, north_m=3)  # within 15 m of both repairs
    link = warranty.link_new_incident(claim)
    assert link is not None
    assert (link.original_incident_id, link.contractor_id, link.original_work_order_id) == (
        newer, second_crew, newer_order.work_order_id
    )
    assert (link.repair_cost, link.merge_distance_m, round(link.distance_m)) == (Decimal("0.00"), Decimal(15), 3)
    assert status_of(db, claim) == "received"
    assert warranty.link_new_incident(claim) is None  # checked once
    [(actor, _, entry)] = audit_rows(db, "incident", claim)
    assert (actor, entry["cause"], entry["rework_assignment"]["contractor_id"]) == (
        "qa_service", "warranty claim", str(second_crew)
    )

    far = new_incident(db, clock, north_m=40)
    assert warranty.link_new_incident(far) is None
    # The sweep checks Incidents whose on_incident_created call was lost.
    unchecked = new_incident(db, clock, north_m=-4)
    assert warranty.link_unchecked_incidents().linked == 1
    assert count(db, "SELECT count(*) FROM rework_assignment WHERE incident_id = :id", id=unchecked) == 1
    assert first_crew != second_crew

    # Expired: the warranty of the newer repair ends on 2027-06-03, the older one on 2027-06-01.
    clock.set(datetime(2027, 6, 3, 8, 0, tzinfo=SAST))
    assert warranty.link_new_incident(new_incident(db, clock, north_m=2)) is None

    # Failure rate (11.8): 1 of the 2 repairs started in June 2026 had a linked Incident.
    report = warranty.failure_rates(JRA_MANAGER, start=date(2026, 6, 1), end=date(2026, 6, 30))
    assert [(r.key, r.repairs, r.failed_repairs, r.failure_rate_pct) for r in report.rows] == [
        ("JRA", 2, 1, Decimal("50.0"))
    ]
    by_contractor = warranty.failure_rates(
        JRA_MANAGER, start=date(2026, 6, 1), end=date(2026, 6, 30), group_by=FailureRateGrouping.CONTRACTOR
    )
    assert {r.key: r.failure_rate_pct for r in by_contractor.rows} == {
        str(first_crew): Decimal("0.0"),
        str(second_crew): Decimal("100.0"),
    }
    assert warranty.failure_rates(JRA_MANAGER, start=date(2026, 7, 1), end=date(2026, 7, 31)).rows == ()
    assert warranty.failure_rates(CPT_MANAGER, start=date(2026, 6, 1), end=date(2026, 6, 30)).rows == ()
    with pytest.raises(AccessDenied):
        warranty.failure_rates(CPT_MANAGER, start=date(2026, 6, 1), end=date(2026, 6, 30), authority_id="JRA")


# --- Drone repair audit hook (23.4) -------------------------------------------------------------


def test_repair_audit_is_decided_once_at_6_and_12_months(
    qa: QAService,
    warranty: WarrantyService,
    db: Connection,
    repair: Repair,
    clock: ManualClock,
    requester: InMemoryRepairAuditRequester,
):
    target = incident(db)
    repair(target)
    qa.record_inspection(INSPECTOR, target, {"result": "pass"})  # warranty from 2026-06-01
    clock.set(datetime(2026, 11, 30, 23, 0, tzinfo=SAST))
    assert warranty.select_repair_audits().decided == 0
    clock.set(datetime(2026, 12, 1, 0, 30, tzinfo=SAST))
    result = warranty.select_repair_audits()
    assert (result.decided, result.selected, result.delivered) == (1, 1, 1)
    [request] = requester.requests
    assert (request.incident_id, request.milestone_months, request.road_segment_id, request.milestone_on) == (
        target, 6, "R-JRA", date(2026, 12, 1)
    )
    assert warranty.select_repair_audits().decided == 0 and len(requester.requests) == 1
    clock.set(datetime(2027, 6, 1, 1, 0, tzinfo=SAST))
    assert warranty.select_repair_audits().selected == 1
    assert [r.milestone_months for r in requester.requests] == [6, 12]


# --- API ----------------------------------------------------------------------------------------


def test_api_status_codes(
    qa: QAService, warranty: WarrantyService, db: Connection, repair: Repair
):
    target = incident(db)
    _, crew = repair(target)
    principal = {"current": INSPECTOR}
    app = FastAPI()
    app.include_router(create_qa_router(qa, warranty, current_principal=lambda: principal["current"]))
    client = TestClient(app)
    url = f"/inspections/{target}/result"

    bad = client.post(url, json={"result": "fail"})
    assert bad.status_code == 422
    assert [e["field"] for e in bad.json()["detail"]["errors"]] == ["failure_reason", "photos"]
    assert client.post(f"/inspections/{uuid4()}/result", json={"result": "pass"}).status_code == 404
    principal["current"] = principal_for(
        "crew-insp", [RoleBinding(Role.CONTRACTOR, contractor_id=crew), RoleBinding(Role.INSPECTOR)], mfa=True
    )
    refused = client.post(url, json={"result": "pass"})
    assert refused.status_code == 403 and "not independent" in refused.json()["detail"]
    principal["current"] = INSPECTOR
    assert [i["incident_id"] for i in client.get("/inspections/pending").json()] == [str(target)]
    done = client.post(url, json={"result": "pass"})
    assert done.status_code == 200 and done.json()["incident_status"] == "closed"
    assert client.post(url, json={"result": "pass"}).status_code == 409

    principal["current"] = JRA_MANAGER
    assert client.get("/authorities/JRA/inspections/overdue").json() == []
    rates = client.get("/warranty/failure-rates", params={"start": "2026-06-01", "end": "2026-06-30"})
    assert rates.status_code == 200 and rates.json()["rows"][0]["repairs"] == 1
    assert client.get("/warranty/failure-rates", params={"start": "2026-06-30", "end": "2026-06-01"}).status_code == 422
    assert client.get("/authorities/CPT/inspections/overdue").status_code == 403
