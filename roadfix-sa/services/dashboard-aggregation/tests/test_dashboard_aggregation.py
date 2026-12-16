"""Dashboard aggregation worker: leaf facts, the unlocated bucket, freshness, events, the close
and reconciliation (Requirements 1.6, 3.9, 3.14, 8.6).

The first tests are pure; the rest run on PostGIS with the seeded Provinces and the Gauteng
Metros JHB and TSH, each with Urban and Rural Settlement_Areas. Authority ``JRA`` (metro road
agency, financial year from 1 July) owns a Road_Segment in JHB. The clock starts on Monday
2026-06-01 09:00 SAST; the Campaign runs on 2 and 3 June with the Province GT as scope.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from celery import Celery
from roadfix_campaigns import CampaignService, InMemoryCampaignNotifier
from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain import (
    CampaignInclusion,
    CampaignStatus,
    DashboardMetric,
    FirstDetectionSource,
    IncidentStatus,
    Role,
    Severity,
)
from roadfix_common.events import IncidentStatusChanged, InMemoryStatusChangeBus, StatusChangeCause
from roadfix_common.finance_events import BudgetAllocationRecorded, InMemoryBudgetEventBus
from roadfix_common.work_order_events import InMemoryWorkOrderEventBus
from roadfix_dashboard_aggregation import (
    DashboardAggregationService,
    DashboardEventConsumer,
    IncidentFact,
    InMemoryReconciliationNotifier,
    MessageOutcome,
    add_metrics,
    fact_contribution,
    sum_metrics,
)
from roadfix_dashboard_aggregation.tasks import (
    DELIVER_ALERTS_TASK,
    RECONCILE_TASK,
    REFRESH_TASK,
    ROAD_LENGTHS_TASK,
    DashboardTasks,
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


def at(day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 6, day, hour, minute, second, tzinfo=SAST)


# --- Pure metric definitions ---------------------------------------------------------------------


def fact(**overrides: Any) -> IncidentFact:
    values: dict[str, Any] = {
        "campaign_id": uuid4(),
        "incident_id": uuid4(),
        "inclusion": CampaignInclusion.REPORTED_DURING_CAMPAIGN,
        "status": IncidentStatus.ASSIGNED,
        "severity": Severity.HIGH,
        "province_id": "GT",
        "municipality_id": "JHB",
        "settlement_area_id": "JHB-U",
        "authority_id": "JRA",
        "source_type": FirstDetectionSource.REPORT,
        "reported_at": at(2, 10),
        "reported_on": date(2026, 6, 2),
        "verified_at": at(2, 11),
        "repaired_at": None,
        "sla_breach_marked_at": None,
        "sla_breach_repair_due_at": None,
        "repaired_within_sla": False,
        "spend": D("0"),
    }
    values.update(overrides)
    return IncidentFact(**values)


def test_fact_contributions_cover_status_severity_sla_and_spend():
    open_high = fact_contribution(fact())
    assert open_high[M.INCIDENTS] == open_high[M.OPEN_BACKLOG] == open_high[M.OPEN_HIGH] == 1
    assert open_high[M.STATUS_ASSIGNED] == open_high[M.VERIFIED] == 1
    assert open_high[M.REPAIRED] == open_high[M.SLA_DIVISOR] == open_high[M.REMOTELY_DETECTED] == 0

    repaired = fact_contribution(fact(status=IncidentStatus.CLOSED, repaired_within_sla=True, spend=D("950.00")))
    assert repaired[M.OPEN_BACKLOG] == 0 and repaired[M.STATUS_CLOSED] == 1
    assert repaired[M.REPAIRED] == repaired[M.REPAIRED_WITHIN_SLA] == repaired[M.SLA_DIVISOR] == 1
    assert repaired[M.SPEND] == D("950.00")

    breached = fact_contribution(
        fact(severity=None, verified_at=None, sla_breach_marked_at=at(3), sla_breach_repair_due_at=at(3),
             source_type=FirstDetectionSource.EDGE_KIT)
    )
    assert breached[M.OPEN_UNGRADED] == breached[M.SLA_BREACH] == breached[M.SLA_BREACH_OPEN] == 1
    assert breached[M.SLA_DIVISOR] == breached[M.REMOTELY_DETECTED] == 1
    assert breached[M.VERIFIED] == breached[M.REPAIRED_WITHIN_SLA] == 0
    assert M.BUDGET_ALLOCATION not in breached


def test_sums_are_additive_over_any_split_of_the_facts():
    facts = [
        fact(),
        fact(settlement_area_id="JHB-R", status=IncidentStatus.REPAIRED, repaired_within_sla=True, spend=D("10.50")),
        fact(settlement_area_id="JHB-R", severity=Severity.LOW, status=IncidentStatus.RECEIVED, verified_at=None),
    ]
    urban = sum_metrics([f for f in facts if f.settlement_area_id == "JHB-U"], D("100.00"))
    rural = sum_metrics([f for f in facts if f.settlement_area_id == "JHB-R"])
    assert add_metrics(urban, rural) == sum_metrics(facts, D("100.00"))
    assert sum_metrics(facts)[M.INCIDENTS] == 3 and sum_metrics([])[M.SPEND] == 0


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
def campaigns(factory: sessionmaker[Session], access: AccessControl) -> CampaignService:
    return CampaignService(factory, access, notifier=InMemoryCampaignNotifier())


@pytest.fixture
def notifier() -> InMemoryReconciliationNotifier:
    return InMemoryReconciliationNotifier()


@pytest.fixture
def service(
    factory: sessionmaker[Session], access: AccessControl, notifier: InMemoryReconciliationNotifier
) -> DashboardAggregationService:
    return DashboardAggregationService(factory, access.audit, notifier=notifier)


@pytest.fixture
def db(db_connection: Connection, factory: sessionmaker[Session], access: AccessControl) -> Connection:
    load_geographic_seed(db_connection)
    GeoExchangeService(factory, access).import_geojson(ADMIN, BOUNDARIES)
    db_connection.execute(
        text(
            "INSERT INTO authority (id, name, authority_type, geographic_unit_id)"
            " VALUES ('JRA', 'Johannesburg Roads', 'metro road agency', 'JHB')"
        )
    )
    db_connection.execute(
        text(
            "INSERT INTO road_segment (id, owner_authority_id, geometry) VALUES ('R-JRA', 'JRA',"
            " ST_SetSRID(ST_MakeLine(ST_MakePoint(28.05, -26.2), ST_MakePoint(28.15, -26.2)), 4326))"
        )
    )
    return db_connection


def incident(
    db: Connection,
    reported: datetime,
    settlement_area: str | None = "JHB-U",
    status: str = "assigned",
    severity: str | None = "Medium",
) -> UUID:
    """An Incident reported at ``reported`` in ``settlement_area`` (``None``: unlocated)."""
    new_id = uuid4()
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, created_at, updated_at, province_id,"
            " municipality_id, settlement_area_id, is_unlocated, authority_id, verified_at)"
            " VALUES (:id, :status, :severity, ST_SetSRID(ST_MakePoint(28.1, -26.2), 4326), :at, :at, :province,"
            " :municipality, :settlement, :unlocated, 'JRA', :verified)"
        ),
        {
            "id": new_id,
            "status": status,
            "severity": severity,
            "at": reported,
            "province": None if settlement_area is None else "GT",
            "municipality": None if settlement_area is None else settlement_area.split("-")[0],
            "settlement": settlement_area,
            "unlocated": settlement_area is None,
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
    """A closed in-house Work_Order for the Incident with its Spend recorded (12.4)."""
    contractor = db.execute(
        text("INSERT INTO contractor (name, is_in_house, authority_id) VALUES ('JRA crew', true, 'JRA') RETURNING id")
    ).scalar_one()
    order = db.execute(
        text(
            "INSERT INTO work_order (authority_id, status, contractor_id, config_snapshot, config_version, created_by,"
            " created_at, closed_at, closed_by) VALUES ('JRA', 'closed', :c, '{}', 0, 'rm-JRA', :at, :at, 'crew')"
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
            " line_count, recorded_at) VALUES (:o, 'JRA', 2025, :at, :cost, 1, :at)"
        ),
        {"o": order, "at": closed_at, "cost": cost},
    )
    db.execute(
        text(
            "INSERT INTO spend_line (work_order_id, incident_id, authority_id, contractor_id, financial_year, closed_at,"
            " geographic_unit_id, repair_cost, area_m2) VALUES (:o, :i, 'JRA', :c, 2025, :at, 'JHB-U', :cost, 1.5)"
        ),
        {"o": order, "i": incident_id, "c": contractor, "at": closed_at, "cost": cost},
    )


def record_budget(db: Connection, splits: dict[str, str]) -> None:
    """The JRA Budget_Allocation for 2025/26 (1 July 2025 to 30 June 2026) with ``splits``."""
    db.execute(
        text(
            "INSERT INTO budget_allocation (authority_id, financial_year, amount, starts_on, ends_on, recorded_at,"
            " recorded_by, updated_at, updated_by) VALUES ('JRA', 2025, 5000.00, '2025-07-01', '2026-06-30',"
            " :at, 'rm-JRA', :at, 'rm-JRA')"
            " ON CONFLICT (authority_id, financial_year) DO NOTHING"
        ),
        {"at": START},
    )
    db.execute(text("DELETE FROM budget_allocation_unit WHERE authority_id = 'JRA'"))
    for unit, amount in splits.items():
        db.execute(
            text(
                "INSERT INTO budget_allocation_unit (authority_id, financial_year, geographic_unit_id, amount)"
                " VALUES ('JRA', 2025, :unit, :amount)"
            ),
            {"unit": unit, "amount": amount},
        )


def create_campaign(campaigns: CampaignService) -> UUID:
    created = campaigns.create_campaign(
        WAR_ROOM,
        {
            "name": "June drive",
            "start_date": "2026-06-02",
            "end_date": "2026-06-03",
            "scope": ["GT"],
            "targets": [{"geographic_unit_id": "GT", "measure": "incidents repaired", "value": 10}],
        },
    )
    return created.campaign_id


def subtree(db: Connection, campaign_id: UUID, unit: str, metric: M) -> Decimal:
    """A parent's value as the metrics API computes it: the sum over its Settlement_Areas."""
    return db.execute(
        text(
            "SELECT COALESCE(sum(a.value), 0) FROM dashboard_aggregate a"
            " JOIN geographic_closure gc ON gc.descendant_id = a.settlement_area_id"
            " WHERE a.campaign_id = :c AND gc.ancestor_id = :unit AND a.metric = :metric"
        ),
        {"c": campaign_id, "unit": unit, "metric": metric.value},
    ).scalar_one()


def pending(db: Connection) -> set[UUID]:
    return set(db.execute(text("SELECT incident_id FROM dashboard_pending_incident")).scalars())


@pytest.fixture
def active(
    db: Connection, campaigns: CampaignService, service: DashboardAggregationService, clock: ManualClock
) -> dict[str, UUID]:
    """An active Campaign built by the sweep, with Incidents open at the start in JHB."""
    ids = {
        "urban": incident(db, at(1, 8)),
        "rural": incident(db, at(1, 8), "JHB-R", status="received", severity=None),
        "closed_before": incident(db, at(1, 8), "TSH-U", status="closed"),
    }
    ids["campaign"] = create_campaign(campaigns)
    assert service.refresh().rebuilt == 0 and service.state(ids["campaign"]) is None  # scheduled
    clock.set(at(2, 0, 1))
    assert campaigns.advance_campaigns().activated == 1
    assert service.refresh().rebuilt == 1
    return ids


# --- Building, the unlocated bucket and freshness -----------------------------------------------


def test_activation_builds_leaf_facts_at_settlement_area_level(
    active: dict[str, UUID], service: DashboardAggregationService, db: Connection
):
    campaign_id = active["campaign"]
    state = service.state(campaign_id)
    assert state is not None and state.campaign_status is CampaignStatus.ACTIVE and state.refreshed_at == at(2, 0, 1)
    leaves = service.leaf_metrics(campaign_id)
    assert set(leaves) == {"JHB-U", "JHB-R"}  # the Incident closed before the start is not included
    assert (leaves["JHB-U"][M.INCIDENTS], leaves["JHB-U"][M.OPEN_MEDIUM], leaves["JHB-U"][M.STATUS_ASSIGNED]) == (1, 1, 1)
    assert (leaves["JHB-R"][M.OPEN_UNGRADED], leaves["JHB-R"][M.STATUS_RECEIVED], leaves["JHB-R"][M.VERIFIED]) == (1, 1, 0)
    assert set(leaves["JHB-U"]) == set(DashboardMetric)
    unlocated = service.unlocated_metrics(campaign_id)
    assert unlocated[M.INCIDENTS] == 0 and M.BUDGET_ALLOCATION not in unlocated
    # Every stored leaf equals the metrics of that Settlement_Area's facts.
    facts = service.facts(campaign_id)
    for unit, metrics in leaves.items():
        assert metrics == sum_metrics([f for f in facts if f.settlement_area_id == unit])
    # The database refuses a leaf that is not a Settlement_Area.
    with pytest.raises(Exception, match="fk_dashboard_aggregate_settlement_area"):
        with db.begin_nested():
            db.execute(
                text(
                    "INSERT INTO dashboard_aggregate (campaign_id, settlement_area_id, metric, value, updated_at)"
                    " VALUES (:c, 'JHB', 'incidents', 1, now())"
                ),
                {"c": campaign_id},
            )


def test_changes_reach_the_metrics_within_one_sweep_and_unlocated_stay_outside_the_tree(
    active: dict[str, UUID], service: DashboardAggregationService, db: Connection, clock: ManualClock
):
    campaign_id = active["campaign"]
    reported = incident(db, at(2, 12), "TSH-U")
    unlocated = incident(db, at(2, 12), None)
    change(db, active["rural"], at(2, 13), status="verified", severity="High", verified_at=at(2, 13))
    assert {reported, unlocated, active["rural"]} <= pending(db)

    clock.set(at(2, 13, 1))
    result = service.refresh()
    assert result.incidents >= 3 and result.failed == 0 and result.refreshed
    assert pending(db) == set()
    state = service.state(campaign_id)
    assert state is not None and state.refreshed_at == at(2, 13, 1)  # the last-updated time (3.14)

    leaves = service.leaf_metrics(campaign_id)
    assert leaves["TSH-U"][M.INCIDENTS] == 1
    assert (leaves["JHB-R"][M.OPEN_HIGH], leaves["JHB-R"][M.OPEN_UNGRADED], leaves["JHB-R"][M.VERIFIED]) == (1, 0, 1)
    assert service.unlocated_metrics(campaign_id)[M.INCIDENTS] == 1
    [unlocated_fact] = [f for f in service.facts(campaign_id) if f.incident_id == unlocated]
    assert unlocated_fact.is_unlocated and unlocated_fact.inclusion is CampaignInclusion.REPORTED_DURING_CAMPAIGN

    # Parents sum their Settlement_Areas; the national total adds the unlocated bucket (3.9).
    assert subtree(db, campaign_id, "JHB", M.INCIDENTS) == 2
    assert subtree(db, campaign_id, "GT", M.INCIDENTS) == 3
    assert subtree(db, campaign_id, "ZA", M.INCIDENTS) + service.unlocated_metrics(campaign_id)[M.INCIDENTS] == 4

    # A War_Room assignment moves the Incident from the unlocated bucket into the tree (1.7).
    change(db, unlocated, at(2, 14), is_unlocated=False, province_id="GT", municipality_id="TSH",
           settlement_area_id="TSH-R")
    clock.set(at(2, 14, 1))
    service.refresh()
    assert service.unlocated_metrics(campaign_id)[M.INCIDENTS] == 0
    assert service.leaf_metrics(campaign_id)["TSH-R"][M.INCIDENTS] == 1
    assert service.mismatches(campaign_id) == {}


def test_events_refresh_status_sla_breach_spend_and_budget(
    active: dict[str, UUID], service: DashboardAggregationService, db: Connection, clock: ManualClock
):
    campaign_id = active["campaign"]
    status_bus, budget_bus = InMemoryStatusChangeBus(), InMemoryBudgetEventBus()
    DashboardEventConsumer(service).subscribe(status_bus, InMemoryWorkOrderEventBus(), budget_bus)

    clock.set(at(2, 15))
    change(db, active["urban"], at(2, 15), status="repaired")
    record_spend(db, active["urban"], at(2, 15), "950.00")
    status_bus.publish(
        IncidentStatusChanged(
            incident_id=active["urban"],
            previous_status=IncidentStatus.SCHEDULED,
            new_status=IncidentStatus.REPAIRED,
            changed_at=at(2, 15),
            actor="crew",
            cause=StatusChangeCause.WORK_ORDER_CLOSED,
            audit_entry_id=1,
        )
    )
    urban = service.leaf_metrics(campaign_id)["JHB-U"]  # no sweep needed
    assert (urban[M.STATUS_REPAIRED], urban[M.REPAIRED], urban[M.REPAIRED_WITHIN_SLA], urban[M.SPEND]) == (
        1, 1, 1, D("950.00"),
    )
    assert active["urban"] not in pending(db)

    # SLA_Breach marked by the Escalation_Service: in the breach list after one sweep (8.6).
    change(db, active["rural"], at(2, 16), status="verified", severity="Critical", verified_at=at(2, 0, 30),
           sla_breach_marked_at=at(2, 16), sla_breach_repair_due_at=at(2, 15, 30))
    service.refresh()
    rural = service.leaf_metrics(campaign_id)["JHB-R"]
    assert (rural[M.SLA_BREACH], rural[M.SLA_BREACH_OPEN], rural[M.SLA_DIVISOR], rural[M.REPAIRED_WITHIN_SLA]) == (
        1, 1, 1, 0,
    )

    record_budget(db, {"JHB-U": "1000.00", "JHB": "500.00"})
    budget_bus.publish(
        BudgetAllocationRecorded(authority_id="JRA", financial_year=2025, recorded_at=START, recorded_by="rm-JRA",
                                 audit_entry_id=2)
    )
    leaves = service.leaf_metrics(campaign_id)
    assert leaves["JHB-U"][M.BUDGET_ALLOCATION] == D("1000.00") and leaves["JHB-R"][M.BUDGET_ALLOCATION] == 0
    held = db.execute(
        text("SELECT geographic_unit_id, is_settlement_area, amount FROM dashboard_budget_fact WHERE campaign_id = :c"
             " ORDER BY 1"),
        {"c": campaign_id},
    ).all()
    assert [tuple(r) for r in held] == [("JHB", False, D("500.00")), ("JHB-U", True, D("1000.00"))]
    assert service.refresh_budgets() == 0  # unchanged figures are not rewritten
    assert service.mismatches(campaign_id) == {}


def test_close_rebuilds_from_frozen_incidents_and_keeps_the_unlocated_bucket(
    active: dict[str, UUID],
    campaigns: CampaignService,
    service: DashboardAggregationService,
    db: Connection,
    clock: ManualClock,
):
    campaign_id = active["campaign"]
    unlocated = incident(db, at(3, 9), None)
    clock.set(at(3, 9, 1))
    service.refresh()
    change(db, active["urban"], at(4, 0, 1), status="repaired", severity="High")  # after the end
    clock.set(at(4, 0, 5))
    assert campaigns.advance_campaigns().closed == 1
    assert service.refresh().rebuilt == 1

    state = service.state(campaign_id)
    assert state is not None and state.campaign_status is CampaignStatus.CLOSED
    urban = service.leaf_metrics(campaign_id)["JHB-U"]
    assert (urban[M.STATUS_ASSIGNED], urban[M.OPEN_MEDIUM], urban[M.REPAIRED]) == (1, 1, 0)  # as at 23:59:59
    assert service.unlocated_metrics(campaign_id)[M.INCIDENTS] == 1

    # Locating the Incident after close changes nothing: the metrics are frozen (2.8).
    change(db, unlocated, at(4, 9), is_unlocated=False, province_id="GT", municipality_id="JHB",
           settlement_area_id="JHB-U")
    clock.set(at(4, 9, 1))
    service.refresh()
    assert service.unlocated_metrics(campaign_id)[M.INCIDENTS] == 1
    assert service.leaf_metrics(campaign_id)["JHB-U"][M.INCIDENTS] == 1
    assert service.mismatches(campaign_id) == {}


# --- Reconciliation -----------------------------------------------------------------------------


def test_reconciliation_alerts_on_mismatch_rebuilds_and_delivers(
    active: dict[str, UUID],
    service: DashboardAggregationService,
    db: Connection,
    clock: ManualClock,
    notifier: InMemoryReconciliationNotifier,
):
    campaign_id = active["campaign"]
    assert service.reconcile().alerts == 0
    db.execute(
        text("UPDATE dashboard_aggregate SET value = value + 5 WHERE campaign_id = :c AND settlement_area_id = 'JHB-U'"
             " AND metric = 'incidents'"),
        {"c": campaign_id},
    )
    db.execute(text("DELETE FROM dashboard_incident_fact WHERE incident_id = :i"), {"i": active["rural"]})
    clock.set(at(2, 1))
    result = service.reconcile()
    assert (result.campaigns, result.mismatched, result.alerts) == (1, 1, 1)
    [alert] = notifier.alerts
    assert alert.campaign_id == campaign_id and alert.repaired
    assert alert.mismatches["leaf aggregates"]["count"] >= 1
    assert alert.mismatches["incident facts missing or stale"]["sample"] == [str(active["rural"])]
    assert "did not reconcile" in alert.message
    assert service.mismatches(campaign_id) == {}
    assert service.leaf_metrics(campaign_id)["JHB-U"][M.INCIDENTS] == 1
    entry = db.execute(
        text("SELECT actor, action_type, new_value FROM audit_log WHERE record_type = 'dashboard_reconciliation_alert'")
    ).one()
    assert (entry.actor, entry.action_type, entry.new_value["repaired"]) == ("dashboard_aggregation", "create", True)
    assert service.deliver_alerts().delivered == 0  # delivered once already
    state = service.state(campaign_id)
    assert state is not None and state.reconciled_at == at(2, 1)


def test_failed_alert_delivery_is_retried(
    active: dict[str, UUID], factory: sessionmaker[Session], access: AccessControl, db: Connection
):
    class Down:
        def __init__(self) -> None:
            self.up = False
            self.alerts: list[Any] = []

        def notify(self, alert: Any) -> None:
            if not self.up:
                raise RuntimeError("pager down")
            self.alerts.append(alert)

    down = Down()
    service = DashboardAggregationService(factory, access.audit, notifier=down)
    db.execute(text("DELETE FROM dashboard_unlocated_aggregate WHERE campaign_id = :c"), {"c": active["campaign"]})
    assert service.reconcile().alerts == 1
    assert service.deliver_alerts().failed == 1
    down.up = True
    assert service.deliver_alerts().delivered == 1 and len(down.alerts) == 1


# --- Event_Bus consumer and tasks ---------------------------------------------------------------


class FakeMessage:
    def __init__(self, value: bytes | None, error: object | None = None) -> None:
        self._value, self._error = value, error

    def value(self) -> bytes | None:
        return self._value

    def error(self) -> object | None:
        return self._error


class FakeBroker:
    """A Kafka consumer double: hands out queued messages and records commits."""

    def __init__(self, messages: list[FakeMessage]) -> None:
        self.messages = list(messages)
        self.committed: list[FakeMessage] = []

    def poll(self, timeout: float) -> FakeMessage | None:
        return self.messages.pop(0) if self.messages else None

    def commit(self, message: FakeMessage, asynchronous: bool) -> None:
        assert asynchronous is False
        self.committed.append(message)


def test_kafka_loop_handles_commits_and_skips_bad_messages(
    active: dict[str, UUID], service: DashboardAggregationService, db: Connection
):
    campaign_id = active["campaign"]
    reported = incident(db, at(2, 9), "TSH-R")
    event = IncidentStatusChanged(
        incident_id=reported,
        previous_status=IncidentStatus.RECEIVED,
        new_status=IncidentStatus.ASSIGNED,
        changed_at=at(2, 9),
        actor="routing_engine",
        cause=StatusChangeCause.ROUTED,
        audit_entry_id=3,
    )
    budget = BudgetAllocationRecorded(authority_id="JRA", financial_year=2025, recorded_at=START, recorded_by="rm",
                                      audit_entry_id=4)
    messages = [
        FakeMessage(json.dumps(event.to_message()).encode()),
        FakeMessage(json.dumps(budget.to_message()).encode()),
        FakeMessage(b"{not json"),
        FakeMessage(json.dumps({"event_type": "work_order.closed", "lines": [{"incident_id": "nope"}]}).encode()),
        FakeMessage(json.dumps({"event_type": "something.else"}).encode()),
        FakeMessage(None, error="broker hiccup"),
    ]
    broker = FakeBroker(messages)
    result = DashboardEventConsumer(service).run(broker, max_messages=10, poll_timeout=0)
    assert (result.polled, result.handled, result.malformed, result.ignored, result.errors) == (6, 2, 2, 1, 1)
    assert len(broker.committed) == 5  # every message but the broker error
    assert service.leaf_metrics(campaign_id)["TSH-R"][M.INCIDENTS] == 1
    consumer = DashboardEventConsumer(service)
    assert consumer.handle_message({"event_type": "finance.budget_allocation_recorded"}) is MessageOutcome.MALFORMED


def test_tasks_register_beat_timers(service: DashboardAggregationService):
    app = Celery("test-dashboard")
    tasks = DashboardTasks(app, service)
    assert set(app.conf.beat_schedule) == {REFRESH_TASK, RECONCILE_TASK, DELIVER_ALERTS_TASK, ROAD_LENGTHS_TASK}
    assert app.conf.beat_schedule[REFRESH_TASK]["schedule"] == 60.0
    assert app.conf.beat_schedule[RECONCILE_TASK]["schedule"] == 3600.0
    assert tasks.refresh.name == REFRESH_TASK
