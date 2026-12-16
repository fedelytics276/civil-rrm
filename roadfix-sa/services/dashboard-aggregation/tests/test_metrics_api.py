"""Metrics API ``GET /campaigns/{id}/metrics`` (Requirements 3.1-3.12, 3.15, 3.16, 8.6).

The first tests are pure; the rest run on PostGIS with the seeded Provinces and, in Gauteng
(GT): the Metro JHB (with an urban boundary) and the District DC48 with its Local Municipality
GT481, each Metro and Local with Urban and Rural Settlement_Areas. Authorities: JRA (JHB), LM481
(GT481) and DCA (DC48). The Campaign runs on 2 and 3 June 2026 with GT as its scope.

Campaign Incidents: ``a`` assigned Medium in JHB-U and ``b`` received, not graded, in JHB-R
(both open at the start); ``c`` High in GT481-U, repaired 12 hours after verification with
R1,000 Spend; ``d`` High in GT481-R, marked with an SLA_Breach; ``e`` unlocated.
Budget_Allocation: JRA R1,000 against JHB-U and R500 against JHB itself; DCA R300 against DC48.
"""

from __future__ import annotations

import csv
import io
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
from roadfix_common.domain import CampaignTargetMeasure, DashboardMetric, IncidentStatus, Role, Severity
from roadfix_dashboard_aggregation import (
    NO_DATA,
    NO_TARGET,
    CampaignMetricsService,
    CampaignMetricsView,
    CampaignNotStarted,
    DashboardAggregationService,
    MetricsFilters,
    MetricsUnavailable,
    UnitView,
    create_metrics_router,
    unit_metrics,
)
from roadfix_dashboard_aggregation.drilldown import (
    TargetKey,
    backlog_band,
    backlog_legend,
    target_result,
)
from roadfix_db.seed import load_geographic_seed
from roadfix_geo_io.importer import GeoExchangeService
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

M = DashboardMetric
D = Decimal
START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
RM_LM481 = principal_for("rm-lm481", [RoleBinding(Role.ROADS_MANAGER, authority_id="LM481")], mfa=True)
RM_JRA = principal_for("rm-jra", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
INSPECTOR = principal_for("inspector-1", [RoleBinding(Role.INSPECTOR)], mfa=True)


def at(day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 6, day, hour, minute, second, tzinfo=SAST)


# --- Pure: derived metrics, targets and map bands --------------------------------------------------


def test_non_additive_values_come_from_the_units_own_sums_with_no_data_for_zero_divisors():
    sums = {M.INCIDENTS: D(5), M.OPEN_BACKLOG: D(3), M.OPEN_UNGRADED: D(1), M.OPEN_HIGH: D(2), M.REPAIRED: D(2),
            M.REPAIRED_WITHIN_SLA: D(1), M.SLA_DIVISOR: D(3), M.SPEND: D("1000.005")}
    metrics = unit_metrics(sums, budget_allocation=D("3000"), paved_km=D("12.5"))
    assert metrics.sla_compliance_rate == D("33.3")  # 1 / 3, not an average of children
    assert metrics.spend == D("1000.01") and metrics.spend_percent_of_budget == D("33.3")
    assert metrics.cost_per_repair == D("500.01")
    assert metrics.severity_mix == {"Low": 0, "Medium": 0, "High": 2, "Critical": 0, "not graded": 1}
    assert metrics.backlog_per_100km == D("24.0") and metrics.backlog_band == 2
    assert set(metrics.status_counts) == {
        IncidentStatus.RECEIVED, IncidentStatus.VERIFIED, IncidentStatus.ASSIGNED, IncidentStatus.SCHEDULED,
        IncidentStatus.REPAIRED, IncidentStatus.CLOSED,
    }

    empty = unit_metrics({})
    assert (empty.sla_compliance_rate, empty.spend_percent_of_budget, empty.cost_per_repair) == (NO_DATA,) * 3
    assert (empty.backlog_per_100km, empty.backlog_band, empty.paved_road_km) == (NO_DATA, NO_DATA, None)
    assert unit_metrics({M.OPEN_BACKLOG: D(4)}, paved_km=D(0)).backlog_per_100km == NO_DATA


def test_targets_show_variance_or_no_target():
    repaired = TargetKey(CampaignTargetMeasure.INCIDENTS_REPAIRED)
    result = target_result(repaired, D("10.0"), D(4))
    assert (result.target, result.actual, result.variance, result.variance_percent) == (D(10), D(4), D(-6), D("-60.0"))
    missing = target_result(repaired, None, D(4))
    assert (missing.target, missing.actual, missing.variance, missing.variance_percent) == (
        NO_TARGET, D(4), NO_TARGET, NO_TARGET,
    )
    rate = TargetKey(CampaignTargetMeasure.SLA_COMPLIANCE_RATE)
    assert target_result(rate, D(80), NO_DATA).variance == NO_DATA
    assert target_result(rate, D(0), D("12.5")).variance_percent == NO_DATA  # zero target


def test_backlog_legend_has_five_bands_with_numeric_boundaries():
    legend = backlog_legend()
    assert len(legend.bands) >= 5
    assert [(b.lower, b.upper) for b in legend.bands] == [
        (D(0), D(10)), (D(10), D(25)), (D(25), D(50)), (D(50), D(100)), (D(100), None),
    ]
    assert [backlog_band(D(v)) for v in ("0", "9.9", "10", "49.9", "100", "500")] == [1, 1, 2, 3, 5, 5]


def test_filters_are_validated_and_described():
    with pytest.raises(ValueError):
        MetricsFilters(reported_from=date(2026, 6, 3), reported_to=date(2026, 6, 2))
    with pytest.raises(ValueError):
        MetricsFilters(road_classes=(6,))
    filters = MetricsFilters(severities=(Severity.HIGH, Severity.LOW), road_classes=(2,), reported_from=date(2026, 6, 2))
    assert filters.needs_facts and not filters.is_empty
    assert filters.describe() == "Severity: Low, High; reported: 2026-06-02 to any; road class: 2"
    assert MetricsFilters().describe() == "none" and MetricsFilters().is_empty


# --- Database fixtures ---------------------------------------------------------------------------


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
    return ManualClock(START)


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def access(factory: sessionmaker[Session], clock: ManualClock) -> AccessControl:
    return AccessControl(factory, AuditLog(clock))


@pytest.fixture
def campaigns(factory: sessionmaker[Session], access: AccessControl) -> CampaignService:
    return CampaignService(factory, access, notifier=InMemoryCampaignNotifier())


@pytest.fixture
def worker(factory: sessionmaker[Session], access: AccessControl) -> DashboardAggregationService:
    return DashboardAggregationService(factory, access.audit)


@pytest.fixture
def api(factory: sessionmaker[Session], access: AccessControl) -> CampaignMetricsService:
    return CampaignMetricsService(factory, access)


def _authority(db: Connection, authority_id: str, kind: str, unit: str) -> None:
    db.execute(
        text("INSERT INTO authority (id, name, authority_type, geographic_unit_id) VALUES (:id, :name, :kind, :unit)"),
        {"id": authority_id, "name": f"{authority_id} roads", "kind": kind, "unit": unit},
    )


def _segment(db: Connection, segment_id: str, authority_id: str, x0: float, x1: float, properties: dict[str, Any]) -> None:
    db.execute(
        text(
            "INSERT INTO road_segment (id, owner_authority_id, geometry, properties) VALUES (:id, :a,"
            " ST_SetSRID(ST_MakeLine(ST_MakePoint(:x0, -26.2), ST_MakePoint(:x1, -26.2)), 4326), CAST(:p AS jsonb))"
        ),
        {"id": segment_id, "a": authority_id, "x0": x0, "x1": x1, "p": json.dumps(properties)},
    )


@pytest.fixture
def db(db_connection: Connection, factory: sessionmaker[Session], access: AccessControl) -> Connection:
    load_geographic_seed(db_connection)
    GeoExchangeService(factory, access).import_geojson(ADMIN, BOUNDARIES)
    _authority(db_connection, "JRA", "metro road agency", "JHB")
    _authority(db_connection, "LM481", "local municipality", "GT481")
    _authority(db_connection, "DCA", "district municipality", "DC48")
    _segment(db_connection, "R-JRA", "JRA", 28.05, 28.15, {"surface": "Paved", "road_class": "R2"})
    _segment(db_connection, "R-LM", "LM481", 28.45, 28.55, {"surface": "gravel", "road_class": "R4"})
    return db_connection


def incident(db: Connection, reported: datetime, settlement_area: str | None, status: str, severity: str | None,
             authority: str) -> UUID:
    new_id = uuid4()
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, created_at, updated_at, province_id,"
            " municipality_id, settlement_area_id, is_unlocated, authority_id, verified_at)"
            " VALUES (:id, :status, :severity, ST_SetSRID(ST_MakePoint(28.1, -26.2), 4326), :at, :at, :province,"
            " :municipality, :settlement, :unlocated, :authority, :verified)"
        ),
        {
            "id": new_id,
            "status": status,
            "severity": severity,
            "at": reported,
            "province": None if settlement_area is None else "GT",
            "municipality": None if settlement_area is None else settlement_area.rsplit("-", 1)[0],
            "settlement": settlement_area,
            "unlocated": settlement_area is None,
            "authority": authority,
            "verified": None if status == "received" else reported,
        },
    )
    return new_id


def change(db: Connection, incident_id: UUID, moment: datetime, **values: Any) -> None:
    assignments = ", ".join(f"{column} = :{column}" for column in values)
    db.execute(
        text(f"UPDATE incident SET {assignments}, updated_at = :moment WHERE id = :id"),
        {**values, "moment": moment, "id": incident_id},
    )


def record_spend(db: Connection, incident_id: UUID, closed_at: datetime, cost: str) -> None:
    contractor = db.execute(
        text("INSERT INTO contractor (name, is_in_house, authority_id) VALUES ('LM crew', true, 'LM481') RETURNING id")
    ).scalar_one()
    order = db.execute(
        text(
            "INSERT INTO work_order (authority_id, status, contractor_id, config_snapshot, config_version, created_by,"
            " created_at, closed_at, closed_by) VALUES ('LM481', 'closed', :c, '{}', 0, 'rm-lm481', :at, :at, 'crew')"
            " RETURNING id"
        ),
        {"c": contractor, "at": closed_at},
    ).scalar_one()
    db.execute(
        text("INSERT INTO work_order_line (work_order_id, incident_id, position, repair_cost) VALUES (:o, :i, 1, :cost)"),
        {"o": order, "i": incident_id, "cost": cost},
    )
    db.execute(
        text(
            "INSERT INTO finance_work_order (work_order_id, authority_id, financial_year, closed_at, total_cost,"
            " line_count, recorded_at) VALUES (:o, 'LM481', 2025, :at, :cost, 1, :at)"
        ),
        {"o": order, "at": closed_at, "cost": cost},
    )
    db.execute(
        text(
            "INSERT INTO spend_line (work_order_id, incident_id, authority_id, contractor_id, financial_year, closed_at,"
            " geographic_unit_id, repair_cost, area_m2) VALUES (:o, :i, 'LM481', :c, 2025, :at, 'GT481-U', :cost, 1.5)"
        ),
        {"o": order, "i": incident_id, "c": contractor, "at": closed_at, "cost": cost},
    )


def record_budget(db: Connection, authority_id: str, total: str, splits: dict[str, str]) -> None:
    db.execute(
        text(
            "INSERT INTO budget_allocation (authority_id, financial_year, amount, starts_on, ends_on, recorded_at,"
            " recorded_by, updated_at, updated_by) VALUES (:a, 2025, :total, '2025-07-01', '2026-06-30',"
            " :at, 'rm', :at, 'rm')"
        ),
        {"a": authority_id, "total": total, "at": START},
    )
    for unit, amount in splits.items():
        db.execute(
            text(
                "INSERT INTO budget_allocation_unit (authority_id, financial_year, geographic_unit_id, amount)"
                " VALUES (:a, 2025, :unit, :amount)"
            ),
            {"a": authority_id, "unit": unit, "amount": amount},
        )


def campaign_definition(start: str = "2026-06-02", end: str = "2026-06-03") -> dict[str, Any]:
    return {
        "name": "June drive",
        "start_date": start,
        "end_date": end,
        "scope": ["GT"],
        "targets": [
            {"geographic_unit_id": "GT", "measure": "incidents repaired", "value": 10},
            {"geographic_unit_id": "JHB", "measure": "SLA compliance rate", "value": 80},
            {"geographic_unit_id": "GT481", "measure": "median repair time", "severity": "High", "value": 24},
        ],
    }


@pytest.fixture
def active(
    db: Connection,
    campaigns: CampaignService,
    worker: DashboardAggregationService,
    clock: ManualClock,
) -> dict[str, UUID]:
    ids = {
        "a": incident(db, at(1, 8), "JHB-U", "assigned", "Medium", "JRA"),
        "b": incident(db, at(1, 8), "JHB-R", "received", None, "JRA"),
    }
    record_budget(db, "JRA", "5000.00", {"JHB-U": "1000.00", "JHB": "500.00"})
    record_budget(db, "DCA", "900.00", {"DC48": "300.00"})
    ids["campaign"] = campaigns.create_campaign(WAR_ROOM, campaign_definition()).campaign_id
    clock.set(at(2, 0, 1))
    assert campaigns.advance_campaigns().activated == 1
    assert worker.refresh().rebuilt == 1
    ids["c"] = incident(db, at(2, 9), "GT481-U", "assigned", "High", "LM481")
    ids["d"] = incident(db, at(2, 9), "GT481-R", "assigned", "High", "LM481")
    ids["e"] = incident(db, at(2, 9), None, "received", None, "JRA")
    change(db, ids["c"], at(2, 21), status="repaired")
    record_spend(db, ids["c"], at(2, 21), "1000.00")
    change(db, ids["d"], at(2, 12), sla_breach_marked_at=at(2, 12), sla_breach_repair_due_at=at(2, 11))
    clock.set(at(2, 22))
    assert worker.refresh().failed == 0
    assert worker.refresh_road_lengths().settlement_areas == 4
    return ids


def units(view: CampaignMetricsView) -> dict[str, UnitView]:
    return {u.key: u for u in (*view.displayed(), *view.path)}


ADDITIVE = ("incidents", "open_backlog", "repaired", "repaired_within_sla", "sla_divisor", "sla_breaches",
            "sla_breaches_open", "verified", "remotely_detected", "spend", "budget_allocation")


def additive(unit: UnitView) -> dict[str, Any]:
    assert unit.metrics is not None
    values = unit.metrics.model_dump()
    return {k: values[k] for k in ADDITIVE} | {
        "status": values["status_counts"], "severity": values["severity_mix"],
    }


def total(*parts: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for part in parts:
        for key, value in part.items():
            if isinstance(value, dict):
                inner = result.setdefault(key, {})
                for k, v in value.items():
                    inner[k] = inner.get(k, 0) + v
            else:
                result[key] = result.get(key, 0) + value
    return result


# --- Drill-down and roll-up ------------------------------------------------------------------------


def test_national_view_sums_provinces_and_shows_unlocated_separately(active: dict[str, UUID], api: CampaignMetricsService):
    view = api.metrics(WAR_ROOM, active["campaign"])
    assert view.campaign_status.value == "active" and view.last_updated == at(2, 22)
    assert view.unit.key == "ZA" and view.path == ()
    [provinces] = view.groups
    assert provinces.name == "Province" and len(provinces.units) == 9
    assert view.unit.metrics is not None and view.unit.metrics.incidents == 4
    assert view.unlocated is not None and view.unlocated.metrics is not None
    assert view.unlocated.metrics.incidents == 1 and view.unlocated.metrics.budget_allocation == 0
    assert additive(view.unit) == total(*(additive(p) for p in provinces.units))
    zero = next(p for p in provinces.units if p.key == "WC")
    assert zero.metrics is not None and zero.metrics.incidents == 0  # zero counts, not missing (3.12)


def test_province_groups_metros_and_districts_and_rolls_up_without_double_counting(
    active: dict[str, UUID], api: CampaignMetricsService
):
    view = api.metrics(WAR_ROOM, active["campaign"], "GT")
    assert [u.key for u in view.path] == ["ZA"]
    assert [(g.name, [u.key for u in g.units]) for g in view.groups] == [("Metro", ["JHB"]), ("District", ["DC48"])]
    found = units(view)
    district = found["DC48"]
    assert [u.key for u in district.children] == ["GT481"] and found["GT481"].parent_name == "DC48"
    # Province = Metro + Local (the District is not added again); District = its Locals (3.4, 3.9).
    province, jhb, local = additive(found["GT"]), additive(found["JHB"]), additive(found["GT481"])
    district_values = additive(district)
    assert {k: v for k, v in district_values.items() if k != "budget_allocation"} == {
        k: v for k, v in local.items() if k != "budget_allocation"
    }
    gt = found["GT"].metrics
    assert gt is not None and gt.incidents == 4 and gt.open_backlog == 3
    assert {k: v for k, v in province.items() if k != "budget_allocation"} == {
        k: v for k, v in total(jhb, local).items() if k != "budget_allocation"
    }
    # Budget_Allocation recorded above Settlement_Area level: counted once, at the unit recorded
    # and its ancestors; the part not in any child is shown separately.
    assert (gt.budget_allocation, gt.budget_allocation_unsplit) == (D("1800.00"), D("300.00"))
    jhb_metrics, district_metrics = found["JHB"].metrics, district.metrics
    assert jhb_metrics is not None and district_metrics is not None
    assert (jhb_metrics.budget_allocation, jhb_metrics.budget_allocation_unsplit) == (D("1500.00"), D("500.00"))
    assert (district_metrics.budget_allocation, district_metrics.budget_allocation_unsplit) == (D("300.00"), D("300.00"))
    assert gt.budget_allocation == jhb_metrics.budget_allocation + found["GT481"].metrics.budget_allocation + D("300")
    # Non-additive values recomputed from the unit's own sums (Property 6, 7).
    assert gt.sla_compliance_rate == D("50.0") and jhb_metrics.sla_compliance_rate == NO_DATA
    assert gt.spend == D("1000.00") and gt.spend_percent_of_budget == D("55.6") and gt.cost_per_repair == D("1000.00")
    assert found["GT481"].metrics.spend_percent_of_budget == NO_DATA and jhb_metrics.cost_per_repair == NO_DATA


def test_municipality_views_split_urban_and_rural_and_district_sums_its_locals(
    active: dict[str, UUID], api: CampaignMetricsService
):
    jhb = api.metrics(WAR_ROOM, active["campaign"], "JHB")
    assert [u.key for u in jhb.path] == ["ZA", "GT"]
    [areas] = jhb.groups
    assert [u.key for u in areas.units] == ["JHB-U", "JHB-R"]
    urban, rural = areas.units
    assert urban.metrics is not None and rural.metrics is not None
    assert urban.metrics.severity_mix["Medium"] == 1 and rural.metrics.severity_mix["not graded"] == 1
    assert urban.metrics.status_counts[IncidentStatus.ASSIGNED] == 1
    assert rural.metrics.status_counts[IncidentStatus.RECEIVED] == 1
    assert jhb.unit.metrics is not None
    assert jhb.unit.metrics.budget_allocation == urban.metrics.budget_allocation + rural.metrics.budget_allocation + D(500)

    district = api.metrics(WAR_ROOM, active["campaign"], "DC48")
    assert [(g.name, [u.key for u in g.units]) for g in district.groups] == [
        ("Local", ["GT481"]), ("Settlement_Area", ["DC48:Urban", "DC48:Rural"]),
    ]
    found = units(district)
    local = api.metrics(WAR_ROOM, active["campaign"], "GT481")
    local_areas = {u.settlement_area: u for u in local.groups[0].units}
    for area in ("Urban", "Rural"):
        assert additive(found[f"DC48:{area}"]) == additive(local_areas[area])
    assert found["DC48:Rural"].metrics.sla_breaches_open == 1


def test_targets_and_map_bands(active: dict[str, UUID], api: CampaignMetricsService):
    view = api.metrics(WAR_ROOM, active["campaign"], "GT")
    found = units(view)

    def target(key: str, measure: CampaignTargetMeasure) -> Any:
        return next(t for t in found[key].targets if t.measure is measure)

    gt = target("GT", CampaignTargetMeasure.INCIDENTS_REPAIRED)
    assert (gt.target, gt.actual, gt.variance, gt.variance_percent) == (D(10), D(1), D(-9), D("-90.0"))
    assert target("JHB", CampaignTargetMeasure.INCIDENTS_REPAIRED).target == NO_TARGET
    sla = target("JHB", CampaignTargetMeasure.SLA_COMPLIANCE_RATE)
    assert (sla.target, sla.actual, sla.variance) == (D(80), NO_DATA, NO_DATA)
    median = target("GT481", CampaignTargetMeasure.MEDIAN_REPAIR_TIME)
    assert (median.severity, median.target, median.actual, median.variance_percent) == (
        Severity.HIGH, D(24), D("12.0"), D("-50.0"),
    )
    # Open backlog per 100 km of paved road: JHB has about 10 km of paved road in its urban area.
    jhb = found["JHB"].metrics
    assert jhb is not None and jhb.paved_road_km is not None and D("9.9") < jhb.paved_road_km < D("10.1")
    assert jhb.backlog_per_100km == D("20.0") and jhb.backlog_band == 2
    local = found["GT481"].metrics
    assert local is not None and local.paved_road_km == 0 and local.backlog_band == NO_DATA  # gravel only
    assert len(view.legend.bands) == 5


# --- Filters ---------------------------------------------------------------------------------------


def test_filters_recalculate_every_displayed_unit(active: dict[str, UUID], api: CampaignMetricsService, db: Connection):
    campaign_id = active["campaign"]
    high = api.metrics(WAR_ROOM, campaign_id, "GT", MetricsFilters(severities=(Severity.HIGH,)))
    found = units(high)
    assert found["GT"].metrics.incidents == 2 and found["JHB"].metrics.incidents == 0
    assert high.filters_applied == "Severity: High"
    # The filtered aggregate and the per-Incident facts give the same values.
    every_authority = MetricsFilters(severities=(Severity.HIGH,), authorities=("JRA", "LM481", "DCA"))
    from_facts = units(api.metrics(WAR_ROOM, campaign_id, "GT", every_authority))
    assert {k: u.metrics for k, u in from_facts.items()} == {k: u.metrics for k, u in found.items()}

    by_authority = units(api.metrics(WAR_ROOM, campaign_id, "GT", MetricsFilters(authorities=("LM481",))))
    assert by_authority["GT"].metrics.incidents == 2 and by_authority["JHB"].metrics.incidents == 0
    assert by_authority["GT"].metrics.budget_allocation == 0  # LM481 recorded no Budget_Allocation

    change(db, active["a"], at(2, 22), road_segment_id="R-JRA")
    by_road = units(api.metrics(WAR_ROOM, campaign_id, "GT", MetricsFilters(road_classes=(2,))))
    assert (by_road["GT"].metrics.incidents, by_road["JHB"].metrics.incidents, by_road["GT481"].metrics.incidents) == (
        1, 1, 0,
    )
    national = api.metrics(WAR_ROOM, campaign_id, filters=MetricsFilters(reported_from=date(2026, 6, 2)))
    assert national.unit.metrics.incidents == 2 and national.unlocated.metrics.incidents == 1


# --- Jurisdiction, export and SLA breach list ------------------------------------------------------


def test_authority_users_see_national_and_provincial_totals_but_only_their_jurisdiction_below(
    active: dict[str, UUID], api: CampaignMetricsService, db: Connection
):
    campaign_id = active["campaign"]
    province = api.metrics(RM_LM481, campaign_id, "GT")
    found = units(province)
    assert found["GT"].metrics is not None and found["GT"].metrics.incidents == 4
    assert found["JHB"].access_limited and found["JHB"].metrics is None
    assert found["DC48"].access_limited and found["GT481"].metrics is not None
    assert province.access_message is not None

    denied_before = db.execute(
        text("SELECT count(*) FROM audit_log WHERE actor = 'rm-lm481' AND record_type = 'campaign_metrics'")
    ).scalar_one()
    outside = api.metrics(RM_LM481, campaign_id, "JHB")
    assert outside.unit.access_limited and outside.unit.metrics is None
    assert all(u.metrics is not None for u in outside.path)  # national and provincial totals stay
    assert all(u.access_limited for u in outside.groups[0].units)
    denied_after = db.execute(
        text("SELECT count(*) FROM audit_log WHERE actor = 'rm-lm481' AND record_type = 'campaign_metrics'")
    ).scalar_one()
    assert denied_after == denied_before + 1
    assert api.metrics(RM_LM481, campaign_id).unlocated is None  # the unlocated count is for the War_Room
    with pytest.raises(AccessDenied):
        api.metrics(INSPECTOR, campaign_id)


def test_csv_export_has_one_row_per_permitted_displayed_unit(active: dict[str, UUID], api: CampaignMetricsService):
    campaign_id = active["campaign"]
    rows = list(csv.DictReader(io.StringIO(api.export_csv(WAR_ROOM, campaign_id, "GT"))))
    assert [r["Geographic_Unit id"] for r in rows] == ["GT", "JHB", "DC48", "GT481"]
    gt = rows[0]
    assert (gt["level"], gt["parent Geographic_Unit"], gt["Campaign Incidents"]) == ("Province", "South Africa", "4")
    assert gt["incidents repaired: target"] == "10.0" and gt["incidents repaired: variance %"] == "-90.0"
    assert rows[1]["incidents repaired: target"] == NO_TARGET and rows[1]["SLA compliance rate %"] == NO_DATA
    assert rows[3]["parent Geographic_Unit"] == "DC48"
    assert gt["applied filters"] == "none" and gt["last updated"] == at(2, 22).isoformat()

    limited = list(csv.DictReader(io.StringIO(api.export_csv(RM_LM481, campaign_id, "GT"))))
    assert [r["Geographic_Unit id"] for r in limited] == ["GT", "GT481"]
    national = list(csv.DictReader(io.StringIO(api.export_csv(WAR_ROOM, campaign_id))))
    assert national[-1]["level"] == "unlocated" and national[-1]["Campaign Incidents"] == "1"


def test_sla_breach_list_shows_open_breaches_within_the_users_view(
    active: dict[str, UUID], api: CampaignMetricsService, worker: DashboardAggregationService, db: Connection,
    clock: ManualClock,
):
    campaign_id = active["campaign"]
    [breach] = api.sla_breaches(WAR_ROOM, campaign_id, "GT")
    assert (breach.incident_id, breach.reference_number, breach.authority_id) == (
        active["d"], str(active["d"]), "LM481",
    )
    assert (breach.severity, breach.settlement_area_id, breach.municipality_id) == (Severity.HIGH, "GT481-R", "GT481")
    assert breach.hours_beyond_sla == D("11.0")
    assert [b.incident_id for b in api.sla_breaches(RM_LM481, campaign_id, "GT")] == [active["d"]]
    assert api.sla_breaches(RM_JRA, campaign_id, "GT") == []
    assert api.sla_breaches(WAR_ROOM, campaign_id, "JHB") == []

    change(db, active["d"], at(2, 23), status="repaired")
    clock.set(at(2, 23, 1))
    worker.refresh()
    assert api.sla_breaches(WAR_ROOM, campaign_id, "GT") == []  # removed once repaired


# --- Endpoints -------------------------------------------------------------------------------------


def test_endpoints(
    active: dict[str, UUID], api: CampaignMetricsService, campaigns: CampaignService, clock: ManualClock
):
    caller = {"principal": WAR_ROOM}
    app = FastAPI()
    app.include_router(create_metrics_router(api, current_principal=lambda: caller["principal"]))
    client = TestClient(app)
    campaign_id = active["campaign"]

    ok = client.get(f"/campaigns/{campaign_id}/metrics", params={"unit": "GT", "severity": ["High"]})
    assert ok.status_code == 200
    body = ok.json()
    assert body["unit"]["key"] == "GT" and body["unit"]["metrics"]["incidents"] == 2
    assert body["filters_applied"] == "Severity: High" and body["unit"]["metrics"]["sla_compliance_rate"] == "50.0"
    national = client.get(f"/campaigns/{campaign_id}/metrics").json()
    assert national["unlocated"]["metrics"]["incidents"] == 1

    assert client.get(f"/campaigns/{campaign_id}/metrics", params={"road_class": 7}).status_code == 422
    bad_dates = client.get(
        f"/campaigns/{campaign_id}/metrics", params={"reported_from": "2026-06-03", "reported_to": "2026-06-02"}
    )
    assert bad_dates.status_code == 422
    assert client.get(f"/campaigns/{campaign_id}/metrics", params={"unit": "NOPE"}).status_code == 404
    assert client.get(f"/campaigns/{uuid4()}/metrics").status_code == 404

    export = client.get(f"/campaigns/{campaign_id}/metrics/export", params={"unit": "GT"})
    assert export.status_code == 200 and export.headers["content-type"].startswith("text/csv")
    assert "attachment" in export.headers["content-disposition"] and export.text.startswith("Campaign,")
    breaches = client.get(f"/campaigns/{campaign_id}/metrics/sla-breaches", params={"unit": "GT"})
    assert breaches.status_code == 200 and [b["incident_id"] for b in breaches.json()] == [str(active["d"])]

    scheduled = campaigns.create_campaign(WAR_ROOM, campaign_definition("2026-06-10", "2026-06-12")).campaign_id
    assert client.get(f"/campaigns/{scheduled}/metrics").status_code == 409
    unbuilt = campaigns.create_campaign(WAR_ROOM, campaign_definition("2026-06-02", "2026-06-05")).campaign_id
    unavailable = client.get(f"/campaigns/{unbuilt}/metrics")
    assert unavailable.status_code == 503 and "retry" in unavailable.json()["detail"]
    with pytest.raises(CampaignNotStarted):
        api.metrics(WAR_ROOM, scheduled)
    with pytest.raises(MetricsUnavailable):
        api.metrics(WAR_ROOM, unbuilt)

    caller["principal"] = INSPECTOR
    assert client.get(f"/campaigns/{campaign_id}/metrics").status_code == 403

