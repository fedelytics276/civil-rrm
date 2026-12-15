"""Finance_Module: financial years, Budget_Allocations, Spend, cost per repair and alerts
(Requirements 12.1-12.9).

The first tests are pure; the rest run on PostGIS with the seeded Provinces and a small
Gauteng boundary set: Metros JHB and TSH, each with Urban and Rural Settlement_Areas.
Authority ``JRA`` (metro road agency, financial year from 1 July) has jurisdiction JHB.
Work_Orders are created and closed through the real Work_Order_Service. The clock starts on
Monday 2026-06-01 09:00 SAST, in JRA's financial year 2025/26.
"""

from __future__ import annotations

import base64
import io
import json
from collections.abc import Callable
from datetime import date, datetime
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
    AuthorityType,
    FinanceAlertKind,
    FinanceAlertRecipient,
    RepairMethod,
    Role,
)
from roadfix_common.work_order_events import InMemoryWorkOrderEventBus
from roadfix_db.seed import load_geographic_seed
from roadfix_finance import (
    BudgetAllocationIn,
    BudgetAllocationRejected,
    BudgetSplitIn,
    CostGrouping,
    FinanceAlertNotification,
    FinanceService,
    InMemoryFinanceNotifier,
    budget_errors,
    create_finance_router,
    default_start_month,
    exceeds_alert_threshold,
    financial_year,
    financial_year_of,
    per_unit,
    percentage_used,
    repair_totals,
)
from roadfix_geo_io.importer import GeoExchangeService
from roadfix_reporting.photos import InMemoryPhotoStore
from roadfix_work_orders.close import CloseRequest, RepairCostIn, WorkOrderClosingService
from roadfix_work_orders.service import WorkOrder, WorkOrderRequest, WorkOrderService
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
POINT = (28.1, -26.2)  # (longitude, latitude), in JHB
JRA_MANAGER = principal_for("rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
TSH_MANAGER = principal_for("rm-TSH", [RoleBinding(Role.ROADS_MANAGER, authority_id="TSH-ROADS")], mfa=True)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)
AUDITOR = principal_for("auditor-1", [RoleBinding(Role.AUDITOR)], mfa=True)
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
D = Decimal


# --- Pure rules ---------------------------------------------------------------------------------


def test_financial_years_start_in_april_or_july():
    assert default_start_month(AuthorityType.SANRAL) == 4
    assert default_start_month(AuthorityType.PROVINCIAL_ROADS_DEPARTMENT) == 4
    for kind in (
        AuthorityType.METRO_ROAD_AGENCY,
        AuthorityType.DISTRICT_MUNICIPALITY,
        AuthorityType.LOCAL_MUNICIPALITY,
    ):
        assert default_start_month(kind) == 7
    april = financial_year_of(date(2026, 3, 31), 4)
    assert (april.start_year, april.starts_on, april.ends_on, april.label) == (
        2025,
        date(2025, 4, 1),
        date(2026, 3, 31),
        "2025/26",
    )
    assert financial_year_of(date(2026, 4, 1), 4).start_year == 2026
    assert financial_year_of(date(2026, 6, 30), 7).start_year == 2025
    july = financial_year_of(date(2026, 7, 1), 7)
    assert (july.label, july.ends_on) == ("2026/27", date(2027, 6, 30))
    assert financial_year(2099, 4).label == "2099/00"
    with pytest.raises(ValueError):
        financial_year(2026, 1)


def test_ratios_round_half_up_threshold_is_exact_and_rework_is_not_a_repair():
    assert percentage_used(D("905.00"), D("1000.00")) == D("90.5")
    assert percentage_used(D("1.00"), D("3.00")) == D("33.3")
    assert percentage_used(D("100.00"), None) is None
    assert not exceeds_alert_threshold(D("900.00"), D("1000.00"))
    assert exceeds_alert_threshold(D("900.01"), D("1000.00"))
    assert not exceeds_alert_threshold(D("5.00"), None)
    assert per_unit(D("1000.00"), 3) == D("333.33")
    assert per_unit(D("0.05"), 2) == D("0.03")
    assert per_unit(D("10.00"), 0) is None and per_unit(D("10.00"), D("0.00")) is None
    totals = repair_totals([(D("500.00"), D("1.50")), (D("0.00"), D("1.50")), (D("250.00"), D("2.50"))])
    assert (totals.spend, totals.repairs, totals.area_m2) == (D("750.00"), 2, D("4.00"))
    assert (totals.cost_per_repair, totals.cost_per_m2) == (D("375.00"), D("187.50"))
    rework_only = repair_totals([(D("0.00"), D("1.00"))])
    assert (rework_only.cost_per_repair, rework_only.cost_per_m2) == (None, None)


def test_budget_errors_name_each_failing_value():
    splits = [
        BudgetSplitIn(geographic_unit_id="JHB-U", amount=D("600.00")),
        BudgetSplitIn(geographic_unit_id="TSH-U", amount=D("100.00")),
        BudgetSplitIn(geographic_unit_id="NOPE", amount=D("100.001")),
        BudgetSplitIn(geographic_unit_id="JHB-U", amount=D("1.00")),
    ]
    within = {"JHB-U": True, "TSH-U": False}
    errors = budget_errors(1999, D("0.00"), splits, within)
    assert [e.field for e in errors] == [
        "financial_year",
        "amount",
        "splits[1].geographic_unit_id",
        "splits[2].geographic_unit_id",
        "splits[2].amount",
        "splits[3].geographic_unit_id",
    ]
    assert "outside the Authority jurisdiction" in errors[2].message
    over = budget_errors(2026, D("500.00"), [BudgetSplitIn(geographic_unit_id="JHB-U", amount=D("500.01"))], within)
    assert [(e.field, e.message) for e in over] == [
        ("splits", "The Geographic_Unit amounts add up to R500.01, more than the Budget_Allocation of R500.00")
    ]
    assert budget_errors(2026, D("999999999999.99"), [], {}) == []
    assert [e.field for e in budget_errors(2026, D("1000000000000.00"), [], {})] == ["amount"]


# --- Database fixtures --------------------------------------------------------------------------


def _box(x0: float, y0: float, x1: float, y1: float) -> dict[str, Any]:
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def _metro(unit_id: str, geometry: dict[str, Any]) -> list[dict[str, Any]]:
    def feature(fid: str, **props: Any) -> dict[str, Any]:
        return {"type": "Feature", "id": fid, "geometry": geometry, "properties": {"name": fid, **props}}

    return [
        feature(unit_id, level="Municipality", parent_id="GT", municipality_type="Metro"),
        feature(f"{unit_id}-U", level="Settlement_Area", parent_id=unit_id, settlement_area="Urban"),
        feature(f"{unit_id}-R", level="Settlement_Area", parent_id=unit_id, settlement_area="Rural"),
    ]


BOUNDARIES = json.dumps(
    {
        "type": "FeatureCollection",
        "features": [*_metro("JHB", _box(28.0, -26.3, 28.2, -26.1)), *_metro("TSH", _box(28.2, -26.3, 28.35, -26.1))],
    }
)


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
def notifier() -> InMemoryFinanceNotifier:
    return InMemoryFinanceNotifier()


@pytest.fixture
def order_events() -> InMemoryWorkOrderEventBus:
    return InMemoryWorkOrderEventBus()


@pytest.fixture
def finance(
    factory: sessionmaker[Session],
    access: AccessControl,
    notifier: InMemoryFinanceNotifier,
    order_events: InMemoryWorkOrderEventBus,
) -> FinanceService:
    service = FinanceService(factory, access, notifier=notifier)
    order_events.subscribe(service.on_work_order_closed)
    return service


@pytest.fixture
def db(db_connection: Connection, factory: sessionmaker[Session], access: AccessControl) -> Connection:
    load_geographic_seed(db_connection)
    GeoExchangeService(factory, access).import_geojson(ADMIN, BOUNDARIES)
    for authority, unit in (("JRA", "JHB"), ("TSH-ROADS", "TSH")):
        db_connection.execute(
            text(
                "INSERT INTO authority (id, name, authority_type, geographic_unit_id)"
                " VALUES (:id, :name, 'metro road agency', :unit)"
            ),
            {"id": authority, "name": f"{authority} Roads", "unit": unit},
        )
        db_connection.execute(
            text(
                "INSERT INTO road_segment (id, owner_authority_id, geometry) VALUES"
                " (:id, :owner, ST_SetSRID(ST_MakeLine(ST_MakePoint(28.0, -26.2), ST_MakePoint(28.2, -26.2)), 4326))"
            ),
            {"id": f"R-{authority}", "owner": authority},
        )
    return db_connection


def incident(db: Connection, settlement_area: str | None = "JHB-U") -> UUID:
    """An assigned JRA Incident at ``POINT`` placed in ``settlement_area`` (``None``: unlocated)."""
    new_id = uuid4()
    municipality = None if settlement_area is None else settlement_area.split("-")[0]
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, authority_id, road_segment_id, created_at,"
            " updated_at, verified_at, assigned_at, province_id, municipality_id, settlement_area_id)"
            " VALUES (:id, 'assigned', 'Medium', ST_SetSRID(ST_MakePoint(:x, :y), 4326), 'JRA', 'R-JRA',"
            " :at, :at, :at, :at, :province, :municipality, :settlement)"
        ),
        {
            "id": new_id,
            "x": POINT[0],
            "y": POINT[1],
            "at": START,
            "province": None if settlement_area is None else "GT",
            "municipality": municipality,
            "settlement": settlement_area,
        },
    )
    return new_id


def contractor(db: Connection, name: str | None = None) -> UUID:
    new_id = uuid4()
    db.execute(
        text("INSERT INTO contractor (id, name, is_in_house, authority_id) VALUES (:id, :name, false, NULL)"),
        {"id": new_id, "name": name or f"Crew {new_id.hex[:6]}"},
    )
    db.execute(
        text(
            "INSERT INTO contractor_accreditation (contractor_id, reference, accredited_on, expires_on)"
            " VALUES (:id, :ref, :start, :end)"
        ),
        {"id": new_id, "ref": f"CIDB-{new_id.hex[:6]}", "start": date(2025, 6, 1), "end": date(2030, 5, 31)},
    )
    return new_id


def _dms(value: float) -> tuple[float, float, float]:
    total = round(abs(value) * 3600, 4)
    degrees, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return float(degrees), float(minutes), round(seconds, 4)


def photo(taken: str) -> dict[str, str]:
    """An in-app camera JPEG at ``POINT`` with EXIF GPS location and capture time, base64-encoded."""
    exif = Image.Exif()
    exif[Base.GPSInfo] = {
        GPS.GPSLatitudeRef: "S",
        GPS.GPSLatitude: _dms(POINT[1]),
        GPS.GPSLongitudeRef: "E",
        GPS.GPSLongitude: _dms(POINT[0]),
    }
    exif[Base.ExifOffset] = {Base.DateTimeOriginal: taken, Base.OffsetTimeOriginal: "+02:00"}
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), (90, 90, 90)).save(buffer, "JPEG", exif=exif.tobytes())
    return {"content_type": "image/jpeg", "data": base64.b64encode(buffer.getvalue()).decode("ascii")}


def repair_body(area: str) -> dict[str, Any]:
    return {
        "arrived_at": "2026-06-01T08:00:00+02:00",
        "repair_method": RepairMethod.HOT_MIX_PATCH.value,
        "materials": [{"name": "Hot-mix asphalt"}],
        "area_m2": area,
        "crew": ["T. Mokoena"],
        "before_photo": photo("2026:06:01 08:05:00"),
        "after_photo": photo("2026:06:01 08:40:00"),
    }


Close = Callable[..., WorkOrder]


@pytest.fixture
def close(
    db: Connection, factory: sessionmaker[Session], access: AccessControl, order_events: InMemoryWorkOrderEventBus
) -> Close:
    """Put Incidents on a JRA Work_Order, record their repairs and close it.

    ``lines`` are ``(incident_id, repair_cost, area_m2)``.
    """
    closing = WorkOrderClosingService(factory, access, photos=InMemoryPhotoStore(), work_order_events=order_events)

    def make(*lines: tuple[UUID, str, str], crew: UUID | None = None) -> WorkOrder:
        ids = [line[0] for line in lines]
        order = WorkOrderService(factory, access).create_work_order(
            JRA_MANAGER, WorkOrderRequest(incident_ids=ids, contractor_id=crew or contractor(db))
        )
        for incident_id, _, area in lines:
            closing.record_repair(JRA_MANAGER, order.work_order_id, incident_id, repair_body(area))
        closed = closing.close_work_order(
            JRA_MANAGER,
            order.work_order_id,
            CloseRequest(repair_costs=[RepairCostIn(incident_id=i, repair_cost=D(cost)) for i, cost, _ in lines]),
        )
        return closed.work_order

    return make


def count(db: Connection, sql: str, **params: Any) -> int:
    return db.execute(text(sql), params).scalar_one()


def audit_rows(db: Connection, record_type: str, record_id: str) -> list[Any]:
    return db.execute(
        text(
            "SELECT actor, action_type, previous_value, new_value FROM audit_log"
            " WHERE record_type = :type AND record_id = :id ORDER BY id"
        ),
        {"type": record_type, "id": record_id},
    ).all()


def budget(amount: str, **splits: str) -> BudgetAllocationIn:
    return BudgetAllocationIn(
        amount=D(amount),
        splits=[BudgetSplitIn(geographic_unit_id=u.replace("_", "-"), amount=D(a)) for u, a in splits.items()],
    )


# --- Financial years and Budget_Allocation (12.1-12.4) -------------------------------------------


def test_authority_financial_year_start_month_defaults_from_type(db: Connection):
    db.execute(
        text(
            "INSERT INTO authority (id, name, authority_type) VALUES ('NRA', 'SANRAL', 'SANRAL'),"
            " ('GT-ROADS', 'Gauteng Roads', 'provincial roads department'), ('DC42', 'Sedibeng', 'district municipality')"
        )
    )
    rows = db.execute(text("SELECT id, financial_year_start_month FROM authority")).all()
    months = {authority_id: month for authority_id, month in rows}
    assert months == {"NRA": 4, "GT-ROADS": 4, "DC42": 7, "JRA": 7, "TSH-ROADS": 7}


# --- Budget_Allocation (12.1-12.3) ----------------------------------------------------------------


def test_roads_manager_records_budget_and_split_with_audit(finance: FinanceService, db: Connection):
    saved = finance.record_budget_allocation(JRA_MANAGER, "JRA", 2026, budget("1000000.00", JHB_U="600000.00"))
    assert (saved.amount, saved.financial_year.label, saved.financial_year.starts_on) == (
        D("1000000.00"),
        "2026/27",
        date(2026, 7, 1),
    )
    assert [(s.geographic_unit_id, s.amount) for s in saved.splits] == [("JHB-U", D("600000.00"))]
    assert saved.unsplit_amount == D("400000.00") and saved.recorded_by == "rm-JRA"

    # Leaving the split out keeps the stored split.
    changed = finance.record_budget_allocation(JRA_MANAGER, "JRA", 2026, {"amount": "1200000.50"})
    assert [(s.geographic_unit_id, s.amount) for s in changed.splits] == [("JHB-U", D("600000.00"))]
    # A new split replaces it; the Municipality and one of its Settlement_Areas are both within JHB.
    changed = finance.record_budget_allocation(
        JRA_MANAGER, "JRA", 2026, budget("1200000.50", JHB="100.00", JHB_R="200.00")
    )
    assert {s.geographic_unit_id for s in changed.splits} == {"JHB", "JHB-R"}

    rows = audit_rows(db, "budget_allocation", "JRA:2026")
    assert [(r.actor, r.action_type) for r in rows] == [
        ("rm-JRA", "create"),
        ("rm-JRA", "change"),
        ("rm-JRA", "change"),
    ]
    assert rows[0].previous_value is None
    assert rows[1].previous_value == {"amount": 1000000.0, "splits": {"JHB-U": 600000.0}}
    assert (rows[1].new_value["amount"], rows[1].new_value["financial_year"]) == (1200000.5, "2026/27")

    # Recording the same values again changes nothing.
    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2026, budget("1200000.50", JHB="100.00", JHB_R="200.00"))
    assert len(audit_rows(db, "budget_allocation", "JRA:2026")) == 3
    assert finance.budget_allocation(WAR_ROOM, "JRA", 2026).amount == D("1200000.50")


def test_rejected_budget_names_each_value_and_keeps_the_stored_one(finance: FinanceService, db: Connection):
    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2026, budget("1000.00", JHB_U="400.00"))
    with pytest.raises(BudgetAllocationRejected) as rejected:
        finance.record_budget_allocation(JRA_MANAGER, "JRA", 2026, budget("1000.00", JHB_U="900.00", TSH_U="200.00"))
    assert [e.field for e in rejected.value.errors] == ["splits[1].geographic_unit_id", "splits"]
    with pytest.raises(BudgetAllocationRejected) as low:
        finance.record_budget_allocation(JRA_MANAGER, "JRA", 2026, {"amount": "300.00"})
    assert [e.field for e in low.value.errors] == ["splits"]
    with pytest.raises(BudgetAllocationRejected) as malformed:
        finance.record_budget_allocation(JRA_MANAGER, "JRA", 2026, {"amount": "lots", "extra": 1})
    assert {e.field for e in malformed.value.errors} == {"amount", "extra"}
    stored = finance.budget_allocation(JRA_MANAGER, "JRA", 2026)
    assert (stored.amount, [(s.geographic_unit_id, s.amount) for s in stored.splits]) == (
        D("1000.00"),
        [("JHB-U", D("400.00"))],
    )
    assert len(audit_rows(db, "budget_allocation", "JRA:2026")) == 1

    for principal in (TSH_MANAGER, WAR_ROOM):
        with pytest.raises(AccessDenied):
            finance.record_budget_allocation(principal, "JRA", 2026, budget("5.00"))
    with pytest.raises(AccessDenied):
        finance.budget_allocation(TSH_MANAGER, "JRA", 2026)


# --- Spend (12.4, 12.5, 12.9) ---------------------------------------------------------------------


def test_spend_recorded_on_close_per_authority_and_unit(
    finance: FinanceService, db: Connection, close: Close, clock: ManualClock
):
    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2025, budget("10000.00", JHB_U="4000.00"))
    urban, rural, unlocated = incident(db, "JHB-U"), incident(db, "JHB-R"), incident(db, None)
    order = close((urban, "1200.00", "2.00"), (rural, "300.50", "1.00"), (unlocated, "99.50", "0.50"))

    summary = finance.summary(JRA_MANAGER, "JRA", 2025)
    assert (summary.spend, summary.budget_allocation, summary.percentage_used) == (
        D("1600.00"),
        D("10000.00"),
        D("16.0"),
    )
    assert (summary.unlocated_spend, summary.closed_work_orders, summary.no_budget_recorded) == (D("99.50"), 1, False)
    units = {u.geographic_unit_id: u for u in summary.units}
    # GT holds the Province of the jurisdiction, which is not shown.
    assert set(units) == {"JHB", "JHB-U", "JHB-R"}
    assert (units["JHB"].spend, units["JHB"].direct_spend) == (D("1500.50"), D("0"))
    assert (units["JHB-U"].spend, units["JHB-U"].budget_allocation, units["JHB-U"].percentage_used) == (
        D("1200.00"),
        D("4000.00"),
        D("30.0"),
    )
    assert units["JHB-R"].percentage_used is None and units["JHB-R"].percentage_used_display == "not available"
    # Property 20: Authority Spend = sum of Geographic_Unit Spend + unlocated = sum of closed repair costs.
    closed_costs = count(
        db,
        "SELECT SUM(l.repair_cost) FROM work_order_line l JOIN work_order o ON o.id = l.work_order_id"
        " WHERE o.authority_id = 'JRA' AND o.status = 'closed'",
    )
    assert sum(u.direct_spend for u in summary.units) + summary.unlocated_spend == summary.spend == closed_costs

    ((actor, action, _, value),) = audit_rows(db, "spend", str(order.work_order_id))
    assert (actor, action, value["financial_year"], value["total_cost"]) == (
        "finance_module",
        "create",
        "2025/26",
        1600.0,
    )

    # Recording is idempotent: the event already recorded it.
    assert finance.record_work_order(order.work_order_id) is None
    assert finance.record_closed_work_orders().recorded == 0
    assert count(db, "SELECT count(*) FROM spend_line") == 3

    # A closure on 1 July falls in JRA's financial year 2026/27.
    clock.set(datetime(2026, 7, 1, 10, 0, tzinfo=SAST))
    close((incident(db, "JHB-U"), "50.00", "1.00"))
    assert finance.summary(WAR_ROOM, "JRA").financial_year.label == "2026/27"
    assert finance.summary(AUDITOR, "JRA", 2026).spend == D("50.00")
    assert finance.summary(JRA_MANAGER, "JRA", 2025).spend == D("1600.00")
    with pytest.raises(AccessDenied):
        finance.summary(TSH_MANAGER, "JRA", 2025)


def test_sweep_records_a_closed_work_order_whose_event_was_lost(
    factory: sessionmaker[Session], access: AccessControl, db: Connection, close: Close
):
    order = close((incident(db), "800.00", "1.00"))
    assert count(db, "SELECT count(*) FROM finance_work_order") == 0
    finance = FinanceService(factory, access)
    assert finance.record_closed_work_orders().recorded == 1
    assert count(db, "SELECT SUM(repair_cost) FROM spend_line WHERE work_order_id = :id", id=order.work_order_id) == D(
        "800.00"
    )


# --- Cost per repair (12.6) -----------------------------------------------------------------------


def test_cost_per_repair_and_square_metre_leave_out_r0_rework(finance: FinanceService, db: Connection, close: Close):
    paid, rework = contractor(db, "Paid Crew"), contractor(db, "Rework Crew")
    close((incident(db, "JHB-U"), "500.00", "2.00"), (incident(db, "JHB-R"), "250.00", "0.50"), crew=paid)
    close((incident(db, "JHB-U"), "0.00", "2.00"), crew=rework)

    (authority,) = finance.cost_report(JRA_MANAGER, 2025).rows
    assert (authority.key, authority.spend, authority.repairs, authority.area_m2) == ("JRA", D("750.00"), 2, D("2.50"))
    assert (authority.cost_per_repair, authority.cost_per_m2) == (D("375.00"), D("300.00"))

    by_contractor = {r.name: r for r in finance.cost_report(AUDITOR, 2025, group_by=CostGrouping.CONTRACTOR).rows}
    assert by_contractor["Rework Crew"].cost_per_repair is None
    assert by_contractor["Rework Crew"].cost_per_m2_display == "not available"
    assert by_contractor["Paid Crew"].cost_per_m2 == D("300.00")

    units = {r.key: r for r in finance.cost_report(JRA_MANAGER, 2025, group_by=CostGrouping.GEOGRAPHIC_UNIT).rows}
    assert (units["JHB-U"].spend, units["JHB-U"].cost_per_repair, units["JHB-U"].cost_per_m2) == (
        D("500.00"),
        D("500.00"),
        D("250.00"),
    )
    assert units["GT"].spend == units["JHB"].spend == D("750.00")
    assert finance.cost_report(TSH_MANAGER, 2025).rows == ()
    with pytest.raises(AccessDenied):
        finance.cost_report(WAR_ROOM, 2025)


# --- Alerts (12.7, 12.8) ----------------------------------------------------------------------------


def test_one_alert_when_spend_first_exceeds_90_percent(
    finance: FinanceService, db: Connection, close: Close, notifier: InMemoryFinanceNotifier
):
    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2025, budget("1000.00"))
    close((incident(db), "900.00", "1.00"))
    assert notifier.notifications == []
    recorded = close((incident(db), "0.01", "1.00"))
    assert count(db, "SELECT count(*) FROM finance_alert") == 1
    assert {n.recipient for n in notifier.notifications} == {
        FinanceAlertRecipient.ROADS_MANAGER,
        FinanceAlertRecipient.WAR_ROOM,
    }
    first = notifier.notifications[0]
    assert (first.kind, first.authority_id, first.financial_year.label) == (
        FinanceAlertKind.BUDGET_90_PERCENT_USED,
        "JRA",
        "2025/26",
    )
    assert (first.spend, first.budget_allocation, first.percentage_used, first.work_order_id) == (
        D("900.01"),
        D("1000.00"),
        D("90.0"),
        recorded.work_order_id,
    )
    assert first.message == (
        "JRA Roads: Spend for financial year 2025/26 is R900.01, which is 90.0% of the Budget_Allocation of R1,000.00."
    )
    # Spend rising further, or the budget changing, raises no second alert.
    close((incident(db), "500.00", "1.00"))
    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2025, budget("1200.00"))
    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2025, budget("5000.00"))
    assert len(notifier.notifications) == 2 and count(db, "SELECT count(*) FROM finance_alert") == 1
    assert finance.summary(WAR_ROOM, "JRA", 2025).budget_alert_raised_at is not None


def test_budget_lowered_below_spend_raises_the_alert_and_failed_delivery_is_retried(
    factory: sessionmaker[Session],
    access: AccessControl,
    db: Connection,
    close: Close,
    order_events: InMemoryWorkOrderEventBus,
):
    class Flaky(InMemoryFinanceNotifier):
        down = True

        def notify(self, notification: FinanceAlertNotification) -> None:
            if self.down:
                raise ConnectionError("notification service unavailable")
            super().notify(notification)

    notifier = Flaky()
    finance = FinanceService(factory, access, notifier=notifier)
    order_events.subscribe(finance.on_work_order_closed)
    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2025, budget("10000.00"))
    close((incident(db), "950.00", "1.00"))
    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2025, budget("1000.00"))
    assert count(db, "SELECT count(*) FROM finance_notification WHERE delivered_at IS NULL AND attempts > 0") == 2
    notifier.down = False
    assert finance.deliver_notifications().delivered == 2
    assert [n.percentage_used for n in notifier.notifications] == [D("95.0"), D("95.0")]
    assert finance.deliver_notifications().delivered == 0


def test_no_budget_recorded_flag_and_alert(
    finance: FinanceService, db: Connection, close: Close, notifier: InMemoryFinanceNotifier
):
    close((incident(db), "400.00", "1.00"))
    close((incident(db), "100.00", "1.00"))
    summary = finance.summary(JRA_MANAGER, "JRA", 2025)
    assert (summary.spend, summary.budget_allocation, summary.percentage_used_display) == (
        D("500.00"),
        None,
        "not available",
    )
    assert summary.no_budget_recorded
    assert [(n.kind, n.recipient, n.spend) for n in notifier.notifications] == [
        (FinanceAlertKind.NO_BUDGET_RECORDED, FinanceAlertRecipient.ROADS_MANAGER, D("400.00")),
        (FinanceAlertKind.NO_BUDGET_RECORDED, FinanceAlertRecipient.WAR_ROOM, D("400.00")),
    ]
    assert "has no budget recorded for financial year 2025/26" in notifier.notifications[0].message
    (flag,) = finance.no_budget_flags(WAR_ROOM)
    assert (flag.authority_id, flag.financial_year.label, flag.spend) == ("JRA", "2025/26", D("500.00"))
    assert finance.no_budget_flags(TSH_MANAGER) == []

    finance.record_budget_allocation(JRA_MANAGER, "JRA", 2025, budget("100000.00"))
    assert not finance.summary(JRA_MANAGER, "JRA", 2025).no_budget_recorded
    assert finance.no_budget_flags(WAR_ROOM) == []


# --- API --------------------------------------------------------------------------------------------


def test_api_records_budget_reports_errors_and_shows_spend(finance: FinanceService, db: Connection, close: Close):
    caller = {"principal": JRA_MANAGER}
    app = FastAPI()
    app.include_router(create_finance_router(finance, current_principal=lambda: caller["principal"]))
    client = TestClient(app)

    bad = client.put(
        "/authorities/JRA/budget-allocations/2025",
        json={"amount": "0", "splits": [{"geographic_unit_id": "TSH", "amount": "1.00"}]},
    )
    assert bad.status_code == 422
    assert [e["field"] for e in bad.json()["detail"]["errors"]] == ["amount", "splits[0].geographic_unit_id"]
    ok = client.put("/authorities/JRA/budget-allocations/2025", json={"amount": "2000.00"})
    assert ok.status_code == 200 and ok.json()["financial_year"]["label"] == "2025/26"

    close((incident(db), "500.00", "1.00"))
    shown = client.get("/authorities/JRA/finance", params={"financial_year": 2025}).json()
    assert (shown["spend"], shown["budget_allocation"], shown["percentage_used_display"]) == (
        "500.00",
        "2000.00",
        "25.0%",
    )
    caller["principal"] = TSH_MANAGER
    assert client.get("/authorities/JRA/finance").status_code == 403
    caller["principal"] = WAR_ROOM
    assert client.get("/authorities/NOPE/finance").status_code == 404
    assert client.get("/finance/no-budget").json() == []


def test_spend_rows_are_exact_decimals(finance: FinanceService, db: Connection, close: Close):
    for cost in ("0.10", "0.20", "0.30"):
        close((incident(db), cost, "0.01"))
    assert finance.summary(JRA_MANAGER, "JRA", 2025).spend == D("0.60")
    assert finance.record_closed_work_orders().recorded == 0
