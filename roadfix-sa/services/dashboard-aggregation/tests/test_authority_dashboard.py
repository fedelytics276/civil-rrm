"""Authority_Dashboard ``GET /authorities/{id}/dashboard`` (Requirements 8.6, 11.6, 15.1-15.6).

The first tests are pure; the rest run on PostGIS with the seeded Provinces and, in Gauteng: the
Metro JHB and the Local Municipality GT481 (under the District DC48), each with Urban and Rural
Settlement_Areas. Authorities JRA (JHB), LM481 (GT481) and DCA (DC48) are municipal, so their
financial year starts in July: on 10 June 2026 the current one is 2025/26.

JRA data: open ``a`` assigned Medium, ``b`` scheduled High with an SLA_Breach due 5 June 12:00,
``u`` received and not graded. Repairs in 2025/26: ``r1`` High by Contractor X, verified 1 May
08:00 and repaired 12 hours later within the SLA, R1,000; ``r2`` High by in-house team Y,
verified 2 May and repaired 48 hours later after its SLA deadline, R3,000. Contractor Z received
a Work_Order that is still open. ``r1``'s warranty has a warranty claim; ``r2``'s inspection is
overdue. Budget_Allocation 2025/26: R10,000.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from roadfix_campaigns import CampaignService, InMemoryCampaignNotifier
from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain import Role, Severity
from roadfix_dashboard_aggregation import (
    NO_DATA,
    AuthorityDashboardService,
    AuthorityNotFound,
    DashboardAggregationService,
    create_authority_dashboard_router,
)
from roadfix_dashboard_aggregation.authority_dashboard import (
    competition_ranks,
    count_or_no_data,
    current_financial_year,
    financial_year_view,
)
from roadfix_db.seed import load_geographic_seed
from roadfix_geo_io.importer import GeoExchangeService
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

D = Decimal
NOW = datetime(2026, 6, 10, 12, 0, tzinfo=SAST)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)
AUDITOR = principal_for("auditor-1", [RoleBinding(Role.AUDITOR)], mfa=True)
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
RM_JRA = principal_for("rm-jra", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
TRIAGE_JRA = principal_for("triage-jra", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="JRA")], mfa=True)


def at(month: int, day: int, hour: int = 0) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=SAST)


# --- Pure ---------------------------------------------------------------------------------------


def test_financial_years_start_in_april_or_july():
    assert current_financial_year(date(2026, 6, 30), 7) == 2025
    assert current_financial_year(date(2026, 7, 1), 7) == 2026
    assert current_financial_year(date(2026, 3, 31), 4) == 2025
    year = financial_year_view(2025, 7)
    assert (year.label, year.starts_on, year.ends_on) == ("2025/26", date(2025, 7, 1), date(2026, 6, 30))
    assert financial_year_view(2099, 4).label == "2099/00"
    with pytest.raises(ValueError):
        financial_year_view(2025, 1)


def test_ranks_highest_rate_first_with_ties_sharing_a_rank_and_no_data_unranked():
    ranks = competition_ranks({"A": (1, 3), "B": (2, 2), "C": (2, 6), "D": (0, 0), "E": (1, 4)})
    assert ranks == {"B": 1, "A": 2, "C": 2, "E": 4}
    assert count_or_no_data(0) == NO_DATA and count_or_no_data(3) == 3


# --- Database fixtures --------------------------------------------------------------------------


def _box(x0: float, y0: float, x1: float, y1: float) -> dict[str, Any]:
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def _feature(fid: str, geometry: dict[str, Any], **props: Any) -> dict[str, Any]:
    return {"type": "Feature", "id": fid, "geometry": geometry, "properties": {"name": fid, **props}}


def _host(unit_id: str, kind: str, geometry: dict[str, Any], **props: Any) -> list[dict[str, Any]]:
    return [
        _feature(unit_id, geometry, level="Municipality", parent_id="GT", municipality_type=kind, **props),
        _feature(f"{unit_id}-U", geometry, level="Settlement_Area", parent_id=unit_id, settlement_area="Urban"),
        _feature(f"{unit_id}-R", geometry, level="Settlement_Area", parent_id=unit_id, settlement_area="Rural"),
    ]


BOUNDARIES = json.dumps(
    {
        "type": "FeatureCollection",
        "features": [
            *_host("JHB", "Metro", _box(28.0, -26.3, 28.2, -26.1), urban_boundary=_box(28.04, -26.25, 28.16, -26.15)),
            _feature("DC48", _box(28.4, -26.3, 28.6, -26.1), level="Municipality", parent_id="GT",
                     municipality_type="District"),
            *_host("GT481", "Local", _box(28.4, -26.3, 28.6, -26.1), district_id="DC48"),
        ],
    }
)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(NOW)


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def access(factory: sessionmaker[Session], clock: ManualClock) -> AccessControl:
    return AccessControl(factory, AuditLog(clock))


@pytest.fixture
def service(factory: sessionmaker[Session], access: AccessControl) -> AuthorityDashboardService:
    return AuthorityDashboardService(factory, access)


class Seed:
    def __init__(self, db: Connection) -> None:
        self.db = db
        self.ids: dict[str, Any] = {}

    def run(self, sql: str, **params: Any) -> Any:
        return self.db.execute(text(sql), params)

    def authority(self, authority_id: str, kind: str, unit: str) -> None:
        self.run(
            "INSERT INTO authority (id, name, authority_type, geographic_unit_id) VALUES (:id, :name, :kind, :unit)",
            id=authority_id, name=f"{authority_id} roads", kind=kind, unit=unit,
        )

    def contractor(self, key: str, name: str, in_house_of: str | None = None) -> UUID:
        self.ids[key] = self.run(
            "INSERT INTO contractor (name, is_in_house, authority_id) VALUES (:n, :h, :a) RETURNING id",
            n=name, h=in_house_of is not None, a=in_house_of,
        ).scalar_one()
        return self.ids[key]

    def incident(self, key: str, status: str, severity: str | None, authority: str, area: str,
                 verified: datetime | None, reported: datetime = at(4, 1), **extra: Any) -> UUID:
        new_id = uuid4()
        self.run(
            "INSERT INTO incident (id, status, severity, location, created_at, updated_at, province_id, municipality_id,"
            " settlement_area_id, authority_id, verified_at, sla_breach_marked_at, sla_breach_repair_due_at)"
            " VALUES (:id, :status, :severity, ST_SetSRID(ST_MakePoint(28.1, -26.2), 4326), :at, :at, 'GT', :mun,"
            " :area, :authority, :verified, :marked, :due)",
            id=new_id, status=status, severity=severity, at=reported, mun=area.rsplit("-", 1)[0], area=area,
            authority=authority, verified=verified, marked=extra.get("marked"), due=extra.get("due"),
        )
        self.run(
            "INSERT INTO report (reference_number, incident_id, channel, location, location_source, submitted_at)"
            " VALUES (:ref, :id, 'mobile app', ST_SetSRID(ST_MakePoint(28.1, -26.2), 4326), 'device GPS', :at)",
            ref=f"RF-{key}", id=new_id, at=reported,
        )
        self.ids[key] = new_id
        return new_id

    def work_order(self, key: str, authority: str, contractor: UUID, created: datetime, closed: datetime | None,
                   incidents: list[UUID]) -> UUID:
        order = self.run(
            "INSERT INTO work_order (authority_id, status, contractor_id, config_snapshot, config_version, created_by,"
            " created_at, closed_at, closed_by) VALUES (:a, :s, :c, '{}', 0, 'rm', :created, :closed, :by) RETURNING id",
            a=authority, s="open" if closed is None else "closed", c=contractor, created=created, closed=closed,
            by=None if closed is None else "crew",
        ).scalar_one()
        for position, incident_id in enumerate(incidents, start=1):
            self.run(
                "INSERT INTO work_order_line (work_order_id, incident_id, position) VALUES (:o, :i, :p)",
                o=order, i=incident_id, p=position,
            )
        self.ids[key] = order
        return order

    def spend(self, order: UUID, incident_id: UUID, authority: str, contractor: UUID, closed: datetime,
              cost: str, financial_year: int = 2025) -> None:
        self.run(
            "INSERT INTO finance_work_order (work_order_id, authority_id, financial_year, closed_at, total_cost,"
            " line_count, recorded_at) VALUES (:o, :a, :fy, :at, :cost, 1, :at)",
            o=order, a=authority, fy=financial_year, at=closed, cost=cost,
        )
        self.run(
            "INSERT INTO spend_line (work_order_id, incident_id, authority_id, contractor_id, financial_year, closed_at,"
            " geographic_unit_id, repair_cost, area_m2) VALUES (:o, :i, :a, :c, :fy, :at, NULL, :cost, 1.5)",
            o=order, i=incident_id, a=authority, c=contractor, fy=financial_year, at=closed, cost=cost,
        )

    def warranty(self, order: UUID, incident_id: UUID, authority: str, contractor: UUID, starts: date) -> UUID:
        return self.run(
            "INSERT INTO warranty (work_order_id, incident_id, authority_id, contractor_id, start_cause, started_at,"
            " starts_on, period_months, expires_on, config_version, location) VALUES (:o, :i, :a, :c,"
            " 'closed without inspection', :at, :d, 12, :exp, 0, ST_SetSRID(ST_MakePoint(28.1, -26.2), 4326))"
            " RETURNING id",
            o=order, i=incident_id, a=authority, c=contractor, at=NOW, d=starts, exp=date(starts.year + 1, starts.month, 1),
        ).scalar_one()


@pytest.fixture
def seed(db_connection: Connection, factory: sessionmaker[Session], access: AccessControl) -> Seed:
    load_geographic_seed(db_connection)
    GeoExchangeService(factory, access).import_geojson(ADMIN, BOUNDARIES)
    s = Seed(db_connection)
    s.authority("JRA", "metro road agency", "JHB")
    s.authority("LM481", "local municipality", "GT481")
    s.authority("DCA", "district municipality", "DC48")
    x = s.contractor("X", "Xcel Paving")
    y = s.contractor("Y", "JRA crew", in_house_of="JRA")
    z = s.contractor("Z", "Zulu Roads")

    s.incident("a", "assigned", "Medium", "JRA", "JHB-U", at(5, 20))
    s.incident("b", "scheduled", "High", "JRA", "JHB-R", at(6, 1), marked=at(6, 5, 12), due=at(6, 5, 12))
    s.incident("u", "received", None, "JRA", "JHB-U", None)
    r1 = s.incident("r1", "repaired", "High", "JRA", "JHB-U", at(5, 1, 8))
    r2 = s.incident("r2", "repaired", "High", "JRA", "JHB-U", at(5, 2), marked=at(5, 3), due=at(5, 3))
    open_on_z = s.incident("z1", "scheduled", "Low", "JRA", "JHB-U", at(6, 1))

    wo1 = s.work_order("wo1", "JRA", x, at(5, 1, 9), at(5, 1, 20), [r1])
    wo2 = s.work_order("wo2", "JRA", y, at(5, 2, 1), at(5, 4), [r2])
    s.work_order("wo3", "JRA", z, at(6, 2), None, [open_on_z])
    s.spend(wo1, r1, "JRA", x, at(5, 1, 20), "1000.00")
    s.spend(wo2, r2, "JRA", y, at(5, 4), "3000.00")
    s.run(
        "INSERT INTO budget_allocation (authority_id, financial_year, amount, starts_on, ends_on, recorded_at,"
        " recorded_by, updated_at, updated_by) VALUES ('JRA', 2025, 10000.00, '2025-07-01', '2026-06-30', :at, 'rm',"
        " :at, 'rm')",
        at=NOW,
    )
    w1 = s.warranty(wo1, r1, "JRA", x, date(2026, 5, 1))
    s.warranty(wo2, r2, "JRA", y, date(2026, 5, 4))
    claim = s.incident("claim", "verified", "Medium", "JRA", "JHB-U", at(6, 3), reported=at(6, 3))
    s.run(
        "INSERT INTO rework_assignment (incident_id, authority_id, contractor_id, cause, warranty_id,"
        " original_work_order_id, created_at, created_by) VALUES (:i, 'JRA', :c, 'warranty claim', :w, :o, :at, 'qa')",
        i=claim, c=x, w=w1, o=wo1, at=at(6, 3),
    )
    s.ids["inspection"] = s.run(
        "INSERT INTO inspection (work_order_id, incident_id, authority_id, contractor_id, severity, selection,"
        " selected_at, work_order_closed_at, due_at, overdue_marked_at) VALUES (:o, :i, 'JRA', :c, 'High',"
        " 'High or Critical', :closed, :closed, :due, :due) RETURNING id",
        o=wo2, i=r2, c=y, closed=at(5, 4), due=at(5, 18),
    ).scalar_one()

    # LM481: one Incident repaired within the SLA, so LM481 ranks above JRA in the Campaign.
    s.incident("lm", "repaired", "Low", "LM481", "GT481-U", at(5, 10))
    return s


# --- Dashboard ----------------------------------------------------------------------------------


def test_dashboard_shows_the_current_financial_year_with_no_data_for_empty_metrics(
    seed: Seed, service: AuthorityDashboardService
):
    view = service.dashboard(RM_JRA, "JRA")
    assert view.financial_year.label == "2025/26" and view.current_financial_year == 2025
    assert view.last_updated == NOW
    # Open Incidents per Severity, current state; zero is "no data" (15.6).
    assert view.open_incidents == {Severity.LOW: 1, Severity.MEDIUM: 2, Severity.HIGH: 1, Severity.CRITICAL: NO_DATA}
    assert view.open_incidents_total == 5
    # Repairs: r1 (12 h, within SLA) and r2 (48 h, after its deadline).
    assert view.repairs == 2 and view.repairs_within_sla == 1
    assert view.sla_compliance_rate == D("50.0")
    assert view.median_repair_hours == {
        Severity.LOW: NO_DATA, Severity.MEDIUM: NO_DATA, Severity.HIGH: D("30.0"), Severity.CRITICAL: NO_DATA,
    }
    assert (view.budget_allocation, view.spend, view.spend_percent_of_budget) == (D("10000.00"), D("4000.00"), D("40.0"))
    assert view.cost_per_repair == D("2000.00")


def test_contractor_table_lists_every_contractor_given_a_work_order_in_the_period(
    seed: Seed, service: AuthorityDashboardService
):
    rows = {row.name: row for row in service.dashboard(WAR_ROOM, "JRA").contractors}
    assert list(rows) == ["JRA crew", "Xcel Paving", "Zulu Roads"]
    x, y, z = rows["Xcel Paving"], rows["JRA crew"], rows["Zulu Roads"]
    assert (x.repairs, x.median_repair_hours, x.spend, x.cost_per_repair) == (1, D("12.0"), D("1000.00"), D("1000.00"))
    assert x.warranty_failure_rate == D("100.0")  # the warranty claim on r1 (11.8)
    assert (y.is_in_house, y.repairs, y.median_repair_hours, y.warranty_failure_rate) == (True, 1, D("48.0"), D("0.0"))
    assert z.work_orders_received == 1
    assert (z.repairs, z.median_repair_hours, z.spend, z.cost_per_repair, z.warranty_failure_rate) == (NO_DATA,) * 5


def test_sla_breach_list_and_inspection_overdue_flags(seed: Seed, service: AuthorityDashboardService):
    view = service.dashboard(RM_JRA, "JRA")
    assert view.sla_breach_count == 1
    [breach] = view.sla_breaches  # r2 is repaired, so only b is listed (8.6)
    assert (breach.reference_number, breach.severity, breach.settlement_area_name) == ("RF-b", Severity.HIGH, "JHB-R")
    assert breach.hours_beyond_sla == D("120.0")
    assert view.inspections_overdue_count == 1
    [overdue] = view.inspections_overdue
    assert (overdue.reference_number, overdue.contractor_name, overdue.due_at) == ("RF-r2", "JRA crew", at(5, 18))


def test_an_earlier_financial_year_without_repairs_or_budget_shows_no_data(
    seed: Seed, service: AuthorityDashboardService
):
    view = service.dashboard(RM_JRA, "JRA", financial_year=2024)
    assert view.financial_year.label == "2024/25" and view.current_financial_year == 2025
    assert (view.repairs, view.sla_compliance_rate, view.cost_per_repair) == (NO_DATA,) * 3
    assert (view.budget_allocation, view.spend, view.spend_percent_of_budget) == (NO_DATA,) * 3
    assert set(view.median_repair_hours.values()) == {NO_DATA}
    assert view.contractors == ()
    assert view.open_incidents[Severity.HIGH] == 1  # open Incidents are current state


def test_campaign_targets_and_rank_by_sla_compliance_rate(
    seed: Seed, factory: sessionmaker[Session], access: AccessControl, service: AuthorityDashboardService
):
    campaigns = CampaignService(factory, access, notifier=InMemoryCampaignNotifier())
    campaign_id = campaigns.create_campaign(
        WAR_ROOM,
        {
            "name": "June drive",
            "start_date": "2026-06-10",
            "end_date": "2026-06-30",
            "scope": ["GT"],
            "targets": [
                {"geographic_unit_id": "GT", "measure": "incidents repaired", "value": 10},
                {"geographic_unit_id": "JHB", "measure": "SLA compliance rate", "value": 80},
                {"geographic_unit_id": "JHB-U", "measure": "incidents repaired", "value": 4},
                {"geographic_unit_id": "GT481", "measure": "incidents repaired", "value": 3},
            ],
        },
    ).campaign_id
    assert service.dashboard(RM_JRA, "JRA").campaigns == ()  # JRA is not a participant yet
    for authority in ("JRA", "LM481", "DCA"):
        seed.run(
            "INSERT INTO campaign_participant (campaign_id, authority_id, confirmed_on, confirmed_at, confirmed_by)"
            " VALUES (:c, :a, '2026-06-10', :at, 'rm')",
            c=campaign_id, a=authority, at=NOW,
        )
    [pending] = service.dashboard(RM_JRA, "JRA").campaigns
    assert not pending.metrics_available and pending.rank is None and pending.targets == ()

    assert DashboardAggregationService(factory, access.audit).refresh().rebuilt == 1
    [standing] = service.dashboard(RM_JRA, "JRA").campaigns
    assert standing.metrics_available and standing.campaign_name == "June drive"
    # JRA: r1 within the SLA; r2 and b breached -> 1 / 3. LM481: 1 / 1. DCA: no Campaign Incidents.
    assert standing.sla_compliance_rate == D("33.3")
    assert (standing.rank, standing.ranked_participants, standing.participants) == (2, 2, 3)
    targets = {(t.geographic_unit_id, t.measure.value): t for t in standing.targets}
    assert set(targets) == {("JHB", "SLA compliance rate"), ("JHB-U", "incidents repaired")}  # JRA's units only
    rate = targets[("JHB", "SLA compliance rate")]
    assert (rate.target, rate.actual, rate.variance) == (D(80), D("33.3"), D("-46.7"))
    repaired = targets[("JHB-U", "incidents repaired")]
    assert (repaired.target, repaired.actual, repaired.variance) == (D(4), D(2), D(-2))

    lm = service.dashboard(principal_for("rm-lm", [RoleBinding(Role.ROADS_MANAGER, authority_id="LM481")], mfa=True),
                           "LM481")
    assert lm.campaigns[0].rank == 1 and [t.geographic_unit_id for t in lm.campaigns[0].targets] == ["GT481"]


# --- Access (15.5) ------------------------------------------------------------------------------


def _denials(db: Connection, actor: str) -> list[Any]:
    return db.execute(
        text(
            "SELECT record_id, new_value FROM audit_log WHERE actor = :actor AND action_type = 'rejected attempt'"
            " AND record_type = 'authority_dashboard' ORDER BY id"
        ),
        {"actor": actor},
    ).all()


def test_other_authorities_are_denied_with_the_attempt_recorded(seed: Seed, service: AuthorityDashboardService):
    with pytest.raises(AccessDenied):
        service.dashboard(RM_JRA, "LM481")
    with pytest.raises(AccessDenied):
        service.dashboard(RM_JRA, "NO-SUCH")  # denied before the Authority is looked up
    with pytest.raises(AccessDenied):
        service.dashboard(TRIAGE_JRA, "JRA")  # the role has no Authority_Dashboard
    assert [r.record_id for r in _denials(seed.db, "rm-jra")] == ["LM481", "NO-SUCH"]
    assert len(_denials(seed.db, "triage-jra")) == 1
    for principal in (WAR_ROOM, AUDITOR, ADMIN):
        assert service.dashboard(principal, "LM481").authority_id == "LM481"
    with pytest.raises(AuthorityNotFound):
        service.dashboard(WAR_ROOM, "NO-SUCH")


def test_authority_options_follow_the_grant(seed: Seed, service: AuthorityDashboardService):
    assert [a.authority_id for a in service.authorities(RM_JRA)] == ["JRA"]
    assert [a.authority_id for a in service.authorities(AUDITOR)] == ["DCA", "JRA", "LM481"]
    with pytest.raises(AccessDenied):
        service.authorities(TRIAGE_JRA)


def test_http_endpoint(seed: Seed, service: AuthorityDashboardService):
    caller = {"principal": RM_JRA}
    app = FastAPI()
    app.include_router(create_authority_dashboard_router(service, current_principal=lambda: caller["principal"]))
    client = TestClient(app)

    response = client.get("/authorities/JRA/dashboard", params={"limit": 1})
    assert response.status_code == 200
    body = response.json()
    assert body["open_incidents"]["Critical"] == NO_DATA and body["spend"] == "4000.00"
    assert body["financial_year"]["label"] == "2025/26" and len(body["sla_breaches"]) == 1

    denied = client.get("/authorities/LM481/dashboard")
    assert denied.status_code == 403 and "LM481" not in denied.text
    assert client.get("/authorities/JRA/dashboard", params={"financial_year": 1999}).status_code == 422
    assert client.get("/authority-dashboard/authorities").json() == [
        {"authority_id": "JRA", "name": "JRA roads", "authority_type": "metro road agency"}
    ]
    caller["principal"] = WAR_ROOM
    assert client.get("/authorities/NO-SUCH/dashboard").status_code == 404
