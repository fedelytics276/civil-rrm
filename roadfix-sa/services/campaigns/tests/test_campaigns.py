"""Campaign_Manager: definitions, notices, participation, transitions and Campaign Incidents
(Requirements 2.1-2.10).

The first tests are pure; the rest run on PostGIS with the seeded Provinces and a small Gauteng
boundary set: Metros JHB and TSH, each with Urban and Rural Settlement_Areas. Authority ``JRA``
owns a Road_Segment inside JHB, ``TSH-ROADS`` one inside TSH that touches the JHB boundary at
one end, and ``IDLE`` owns no Road_Segment. The clock starts on Monday 2026-06-01 09:00 SAST.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from celery import Celery
from fastapi import FastAPI
from fastapi.testclient import TestClient
from roadfix_campaigns import (
    CampaignDefinitionIn,
    CampaignRejected,
    CampaignService,
    CampaignTargetIn,
    InMemoryCampaignNotifier,
    ParticipationRejected,
    ParticipationRejectionReason,
    campaign_inclusion,
    campaign_incidents,
    campaign_window,
    campaigns_including,
    create_campaign_router,
    definition_errors,
    due_status,
    frozen_incidents,
    initial_status,
    target_value_error,
)
from roadfix_campaigns.tasks import ADVANCE_CAMPAIGNS_TASK, DELIVER_NOTIFICATIONS_TASK, CampaignTasks
from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain import (
    CampaignInclusion,
    CampaignStatus,
    CampaignTargetMeasure,
    GeographicLevel,
    IncidentStatus,
    Role,
    Severity,
)
from roadfix_db.seed import load_geographic_seed
from roadfix_geo_io.importer import GeoExchangeService
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)
JRA_MANAGER = principal_for("rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
TSH_MANAGER = principal_for("rm-TSH", [RoleBinding(Role.ROADS_MANAGER, authority_id="TSH-ROADS")], mfa=True)
IDLE_MANAGER = principal_for("rm-IDLE", [RoleBinding(Role.ROADS_MANAGER, authority_id="IDLE")], mfa=True)
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
D = Decimal
M = CampaignTargetMeasure


def target(unit: str = "GT", measure: M = M.INCIDENTS_REPAIRED, value: Any = 500, **extra: Any) -> dict[str, Any]:
    return {"geographic_unit_id": unit, "measure": measure.value, "value": value, **extra}


def definition(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "Winter pothole drive",
        "start_date": "2026-07-01",
        "end_date": "2026-09-30",
        "scope": ["GT"],
        "targets": [target()],
    }
    body.update(overrides)
    return body


# --- Pure rules ---------------------------------------------------------------------------------


def test_definition_errors_name_each_failing_field():
    units = {"ZA": GeographicLevel.NATIONAL, "GT": GeographicLevel.PROVINCE, "JHB-U": GeographicLevel.SETTLEMENT_AREA}
    bad = CampaignDefinitionIn(
        name="x" * 101,
        start_date=date(2027, 6, 2),
        end_date=date(2027, 6, 1),
        scope=["ZA", "GT", "JHB-U", "NOPE", "GT"],
        targets=[
            CampaignTargetIn(geographic_unit_id="GT", measure=M.INCIDENTS_REPAIRED, value=D("0")),
            CampaignTargetIn(geographic_unit_id="GT", measure=M.MEDIAN_REPAIR_TIME, value=D("10")),
            CampaignTargetIn(geographic_unit_id="GT", measure=M.SLA_COMPLIANCE_RATE, value=D("92.55")),
            CampaignTargetIn(measure=None, value=None),
        ],
    )
    errors = definition_errors(bad, date(2026, 6, 1), units, {"GT": True})
    assert [e.field for e in errors] == [
        "name",
        "start_date",
        "end_date",
        "scope[2]",
        "scope[3]",
        "scope[4]",
        "scope",
        "targets[0].value",
        "targets[1].severity",
        "targets[2].value",
        "targets[3].geographic_unit_id",
        "targets[3].measure",
        "targets[3].value",
    ]
    missing = definition_errors(CampaignDefinitionIn(), date(2026, 6, 1), {}, {})
    assert [e.field for e in missing] == ["name", "start_date", "end_date", "scope", "targets"]
    ok = CampaignDefinitionIn(
        name="Drive",
        start_date=date(2027, 6, 1),  # exactly 365 days ahead
        end_date=date(2027, 6, 1),
        scope=["GT"],
        targets=[CampaignTargetIn(geographic_unit_id="GT", measure=M.SLA_COMPLIANCE_RATE, value=D("100.0"))],
    )
    assert definition_errors(ok, date(2026, 6, 1), units, {"GT": True}) == []
    outside = definition_errors(ok, date(2026, 6, 1), units, {"GT": False})
    assert [e.field for e in outside] == ["targets[0].geographic_unit_id"]


@pytest.mark.parametrize(
    ("measure", "value", "ok"),
    [
        (M.INCIDENTS_REPAIRED, "1", True),
        (M.INCIDENTS_REPAIRED, "1000000", True),
        (M.INCIDENTS_REPAIRED, "1000001", False),
        (M.INCIDENTS_REPAIRED, "2.5", False),
        (M.MEDIAN_REPAIR_TIME, "8760", True),
        (M.MEDIAN_REPAIR_TIME, "0", False),
        (M.MEDIAN_REPAIR_TIME, "8761", False),
        (M.SLA_COMPLIANCE_RATE, "0", True),
        (M.SLA_COMPLIANCE_RATE, "92.5", True),
        (M.SLA_COMPLIANCE_RATE, "92.50", True),
        (M.SLA_COMPLIANCE_RATE, "92.55", False),
        (M.SLA_COMPLIANCE_RATE, "100.1", False),
        (M.SLA_COMPLIANCE_RATE, "-0.1", False),
    ],
)
def test_target_ranges(measure: M, value: str, ok: bool):
    assert (target_value_error(measure, D(value)) is None) is ok


def test_window_and_status_follow_sast_boundaries():
    window = campaign_window(date(2026, 7, 1), date(2026, 7, 31))
    assert window.starts_at == datetime(2026, 7, 1, 0, 0, tzinfo=SAST)
    assert window.ends_at == datetime(2026, 8, 1, 0, 0, tzinfo=SAST)
    assert window.metrics_frozen_at == datetime(2026, 7, 31, 23, 59, 59, tzinfo=SAST)
    assert initial_status(date(2026, 6, 2), date(2026, 6, 1)) is CampaignStatus.SCHEDULED
    assert initial_status(date(2026, 6, 1), date(2026, 6, 1)) is CampaignStatus.ACTIVE
    assert initial_status(date(2026, 5, 1), date(2026, 6, 1)) is CampaignStatus.ACTIVE
    scheduled = CampaignStatus.SCHEDULED
    assert due_status(scheduled, window, datetime(2026, 6, 30, 23, 59, 59, tzinfo=SAST)) is scheduled
    # 22:00 UTC on 30 June is 00:00 SAST on 1 July.
    assert due_status(scheduled, window, datetime(2026, 6, 30, 22, 0, tzinfo=timezone.utc)) is CampaignStatus.ACTIVE
    assert due_status(CampaignStatus.ACTIVE, window, window.metrics_frozen_at) is CampaignStatus.ACTIVE
    assert due_status(CampaignStatus.ACTIVE, window, window.ends_at) is CampaignStatus.CLOSED
    assert due_status(scheduled, window, window.ends_at + timedelta(days=3)) is CampaignStatus.CLOSED
    assert due_status(CampaignStatus.CLOSED, window, window.starts_at) is CampaignStatus.CLOSED


def test_campaign_inclusion_rule():
    window = campaign_window(date(2026, 7, 1), date(2026, 7, 31))
    before, during = window.starts_at - timedelta(days=3), window.starts_at + timedelta(hours=5)

    def rule(**kw: Any) -> CampaignInclusion | None:
        args = {
            "starts_at": window.starts_at,
            "ends_at": window.ends_at,
            "located_in_scope": True,
            "reported_at": before,
            "status_at_start": IncidentStatus.ASSIGNED,
        }
        return campaign_inclusion(**{**args, **kw})

    assert rule() is CampaignInclusion.OPEN_AT_START
    assert rule(status_at_start=IncidentStatus.REPAIRED) is CampaignInclusion.OPEN_AT_START
    assert rule(status_at_start=IncidentStatus.CLOSED) is None
    assert rule(status_at_start=IncidentStatus.REJECTED) is None
    assert rule(reported_at=during, status_at_start=None) is CampaignInclusion.REPORTED_DURING_CAMPAIGN
    assert rule(reported_at=window.metrics_frozen_at) is CampaignInclusion.REPORTED_DURING_CAMPAIGN
    assert rule(reported_at=window.ends_at) is None
    assert rule(located_in_scope=False) is None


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
SEGMENTS = {
    "JRA": ("JHB", (28.05, -26.2), (28.15, -26.2)),
    # Inside TSH; its west end touches the JHB boundary only.
    "TSH-ROADS": ("TSH", (28.2, -26.2), (28.3, -26.2)),
    "IDLE": ("JHB", None, None),
}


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
def notifier() -> InMemoryCampaignNotifier:
    return InMemoryCampaignNotifier()


@pytest.fixture
def campaigns(factory: sessionmaker[Session], access: AccessControl, notifier: InMemoryCampaignNotifier) -> CampaignService:
    return CampaignService(factory, access, notifier=notifier)


@pytest.fixture
def db(db_connection: Connection, factory: sessionmaker[Session], access: AccessControl) -> Connection:
    load_geographic_seed(db_connection)
    GeoExchangeService(factory, access).import_geojson(ADMIN, BOUNDARIES)
    for authority, (unit, a, b) in SEGMENTS.items():
        db_connection.execute(
            text(
                "INSERT INTO authority (id, name, authority_type, geographic_unit_id)"
                " VALUES (:id, :name, 'metro road agency', :unit)"
            ),
            {"id": authority, "name": f"{authority} Roads", "unit": unit},
        )
        if a is not None:
            db_connection.execute(
                text(
                    "INSERT INTO road_segment (id, owner_authority_id, geometry) VALUES (:id, :owner,"
                    " ST_SetSRID(ST_MakeLine(ST_MakePoint(:ax, :ay), ST_MakePoint(:bx, :by)), 4326))"
                ),
                {"id": f"R-{authority}", "owner": authority, "ax": a[0], "ay": a[1], "bx": b[0], "by": b[1]},
            )
    for subject, authority, active in (("rm-JRA", "JRA", True), ("rm-JRA-2", "JRA", True), ("rm-JRA-old", "JRA", False)):
        user_id = db_connection.execute(
            text("INSERT INTO app_user (subject, is_active) VALUES (:s, :active) RETURNING id"),
            {"s": subject, "active": active},
        ).scalar_one()
        db_connection.execute(
            text("INSERT INTO user_role_binding (user_id, role, authority_id) VALUES (:u, :role, :a)"),
            {"u": user_id, "role": Role.ROADS_MANAGER.value, "a": authority},
        )
    return db_connection


def incident(db: Connection, at: datetime, settlement_area: str | None = "JHB-U", status: str = "assigned") -> UUID:
    """An Incident reported at ``at`` in ``settlement_area`` (``None``: unlocated)."""
    new_id = uuid4()
    municipality = None if settlement_area is None else settlement_area.split("-")[0]
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, created_at, updated_at, province_id, municipality_id,"
            " settlement_area_id, is_unlocated)"
            " VALUES (:id, :status, 'Medium', ST_SetSRID(ST_MakePoint(28.1, -26.2), 4326), :at, :at, :province,"
            " :municipality, :settlement, :unlocated)"
        ),
        {
            "id": new_id,
            "status": status,
            "at": at,
            "province": None if settlement_area is None else "GT",
            "municipality": municipality,
            "settlement": settlement_area,
            "unlocated": settlement_area is None,
        },
    )
    return new_id


def change(db: Connection, incident_id: UUID, at: datetime, status: str, severity: str = "Medium") -> None:
    db.execute(
        text("UPDATE incident SET status = :status, severity = :severity, updated_at = :at WHERE id = :id"),
        {"id": incident_id, "status": status, "severity": severity, "at": at},
    )


def audit_rows(db: Connection, record_type: str, record_id: str) -> list[Any]:
    return db.execute(
        text(
            "SELECT actor, action_type, previous_value, new_value FROM audit_log"
            " WHERE record_type = :type AND record_id = :id ORDER BY id"
        ),
        {"type": record_type, "id": record_id},
    ).all()


def at(day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 6, day, hour, minute, second, tzinfo=SAST)


# --- Creation and notices (2.1-2.5) -------------------------------------------------------------


def test_create_scheduled_campaign_records_audit_and_notifies_authorities_in_scope(
    campaigns: CampaignService, db: Connection, notifier: InMemoryCampaignNotifier
):
    created = campaigns.create_campaign(
        WAR_ROOM,
        definition(
            targets=[
                target("GT"),
                target("JHB", M.MEDIAN_REPAIR_TIME, 72, severity="High"),
                target("TSH-U", M.SLA_COMPLIANCE_RATE, "92.5"),
            ]
        ),
    )
    assert created.status is CampaignStatus.SCHEDULED and created.activated_at is None
    assert created.scope_level is GeographicLevel.PROVINCE
    assert [u.geographic_unit_id for u in created.scope] == ["GT"]
    assert [(t.geographic_unit_id, t.measure, t.severity, t.value) for t in created.targets] == [
        ("GT", M.INCIDENTS_REPAIRED, None, D("500")),
        ("JHB", M.MEDIAN_REPAIR_TIME, Severity.HIGH, D("72")),
        ("TSH-U", M.SLA_COMPLIANCE_RATE, None, D("92.5")),
    ]
    assert created.starts_at == datetime(2026, 7, 1, tzinfo=SAST)
    assert created.notified_authorities == ("JRA", "TSH-ROADS")
    [entry] = audit_rows(db, "campaign", str(created.campaign_id))
    assert (entry.actor, entry.action_type, entry.new_value["status"]) == ("war-room-1", "create", "scheduled")
    sent = {n.authority_id: n.recipients for n in notifier.notifications}
    assert sent == {"JRA": ("rm-JRA", "rm-JRA-2"), "TSH-ROADS": ()}
    assert campaigns.deliver_notifications().delivered == 0  # all delivered at creation


def test_campaign_starting_today_is_active_and_scope_limits_notices(campaigns: CampaignService, db: Connection):
    created = campaigns.create_campaign(
        WAR_ROOM, definition(start_date="2026-06-01", scope=["JHB"], targets=[target("JHB-R")])
    )
    assert created.status is CampaignStatus.ACTIVE and created.activated_at == START
    # TSH-ROADS's segment only touches the JHB boundary.
    assert created.notified_authorities == ("JRA",)
    national = campaigns.create_campaign(WAR_ROOM, definition(scope=["ZA"], targets=[target("TSH")]))
    assert national.scope_level is GeographicLevel.NATIONAL
    assert national.notified_authorities == ("JRA", "TSH-ROADS")


def test_rejected_definition_creates_nothing_and_returns_values_as_entered(campaigns: CampaignService, db: Connection):
    body = definition(
        name="",
        end_date="2026-06-30",
        scope=["JHB", "JHB-U"],
        targets=[target("TSH"), target("JHB", M.SLA_COMPLIANCE_RATE, "100.5")],
    )
    with pytest.raises(CampaignRejected) as rejected:
        campaigns.create_campaign(WAR_ROOM, body)
    assert [e.field for e in rejected.value.errors] == [
        "name",
        "end_date",
        "scope[1]",
        "targets[1].value",
    ]
    assert rejected.value.submitted == body
    with pytest.raises(CampaignRejected) as outside:
        campaigns.create_campaign(WAR_ROOM, definition(scope=["JHB"], targets=[target("TSH")]))
    assert [(e.field, e.message) for e in outside.value.errors] == [
        ("targets[0].geographic_unit_id", "The Geographic_Unit TSH is outside the Campaign geographic scope")
    ]
    with pytest.raises(CampaignRejected) as malformed:
        campaigns.create_campaign(WAR_ROOM, definition(start_date="soon", targets=[target(value="many")]))
    assert {e.field for e in malformed.value.errors} == {"start_date", "targets[0].value"}
    assert db.execute(text("SELECT count(*) FROM campaign")).scalar_one() == 0
    with pytest.raises(AccessDenied):
        campaigns.create_campaign(JRA_MANAGER, definition())


# --- Participation (2.6, 2.10) ------------------------------------------------------------------


def test_participation_confirmation_and_rejections(campaigns: CampaignService, db: Connection, clock: ManualClock):
    created = campaigns.create_campaign(
        WAR_ROOM, definition(start_date="2026-06-02", end_date="2026-06-03", scope=["JHB"], targets=[target("JHB")])
    )
    participant = campaigns.confirm_participation(JRA_MANAGER, created.campaign_id, "JRA")
    assert (participant.authority_id, participant.confirmed_on, participant.confirmed_by) == ("JRA", date(2026, 6, 1), "rm-JRA")
    assert campaigns.confirm_participation(JRA_MANAGER, created.campaign_id, "JRA") == participant
    [entry] = audit_rows(db, "campaign_participant", f"{created.campaign_id}:JRA")
    assert (entry.action_type, entry.new_value["confirmed_on"]) == ("create", "2026-06-01")

    for manager, authority in ((TSH_MANAGER, "TSH-ROADS"), (IDLE_MANAGER, "IDLE")):
        with pytest.raises(ParticipationRejected) as refused:
            campaigns.confirm_participation(manager, created.campaign_id, authority)
        assert refused.value.reason is ParticipationRejectionReason.NO_ROAD_SEGMENT_IN_SCOPE
    with pytest.raises(AccessDenied):
        campaigns.confirm_participation(TSH_MANAGER, created.campaign_id, "JRA")

    clock.set(at(4, 0, 0, 1))  # end date passed, not yet closed by the sweep
    with pytest.raises(ParticipationRejected) as closed:
        campaigns.confirm_participation(JRA_MANAGER, created.campaign_id, "JRA")
    assert closed.value.reason is ParticipationRejectionReason.CAMPAIGN_CLOSED
    campaigns.advance_campaigns()
    assert [p.authority_id for p in campaigns.campaign(TSH_MANAGER, created.campaign_id).participants] == ["JRA"]


# --- Transitions, Campaign Incidents and the freeze (2.7-2.9) -----------------------------------


def test_transitions_include_campaign_incidents_and_freeze_them_at_close(
    campaigns: CampaignService, db: Connection, clock: ManualClock
):
    open_before = incident(db, at(1, 8))
    closed_before = incident(db, at(1, 8))
    change(db, closed_before, at(1, 8, 30), "closed")
    closed_during = incident(db, at(1, 8))
    other_metro = incident(db, at(1, 8), "TSH-U")
    created = campaigns.create_campaign(
        WAR_ROOM, definition(start_date="2026-06-02", end_date="2026-06-03", scope=["JHB"], targets=[target("JHB")])
    )
    campaign_id = created.campaign_id
    assert campaigns.incidents(campaign_id) == []

    clock.set(at(1, 23, 59, 59))
    assert campaigns.advance_campaigns().activated == 0
    clock.set(at(2, 0, 1))
    assert campaigns.advance_campaigns().activated == 1
    assert campaigns.campaign(WAR_ROOM, campaign_id).status is CampaignStatus.ACTIVE
    live = {r.incident_id: r.inclusion for r in campaigns.incidents(campaign_id)}
    assert live == {open_before: CampaignInclusion.OPEN_AT_START, closed_during: CampaignInclusion.OPEN_AT_START}

    reported = incident(db, at(2, 12))
    unlocated = incident(db, at(2, 12), None)
    change(db, closed_during, at(3, 8), "closed")
    assert campaigns_including(db, reported) == [campaign_id]
    assert campaigns_including(db, unlocated) == [] and campaigns_including(db, other_metro) == []

    clock.set(at(3, 23, 59, 59))
    assert campaigns.advance_campaigns().closed == 0
    after_end = incident(db, at(4, 0, 0, 10))
    change(db, open_before, at(4, 0, 1), "repaired", "High")  # after the end: not in the frozen metrics
    clock.set(at(4, 0, 5))
    assert campaigns.advance_campaigns().closed == 1

    closed = campaigns.campaign(WAR_ROOM, campaign_id)
    assert closed.status is CampaignStatus.CLOSED and closed.closed_at == at(4, 0, 5)
    assert closed.metrics_frozen_at == at(3, 23, 59, 59)
    frozen = {f.incident_id: (f.inclusion, f.status, f.severity) for f in frozen_incidents(db, campaign_id)}
    assert frozen == {
        open_before: (CampaignInclusion.OPEN_AT_START, IncidentStatus.ASSIGNED, Severity.MEDIUM),
        closed_during: (CampaignInclusion.OPEN_AT_START, IncidentStatus.CLOSED, Severity.MEDIUM),
        reported: (CampaignInclusion.REPORTED_DURING_CAMPAIGN, IncidentStatus.ASSIGNED, Severity.MEDIUM),
    }
    assert {r.incident_id for r in campaign_incidents(db, campaign_id)} == set(frozen)
    # No Incident is added after close, even one back-dated into the Campaign window.
    incident(db, at(3, 12))
    assert {r.incident_id for r in campaigns.incidents(campaign_id)} == set(frozen)
    assert campaigns_including(db, after_end) == [] and campaigns_including(db, open_before) == [campaign_id]
    assert campaigns.advance_campaigns().closed == 0

    activated, closing = audit_rows(db, "campaign", str(campaign_id))[1:]
    assert (activated.actor, activated.previous_value, activated.new_value["status"]) == (
        "campaign_manager",
        {"status": "scheduled"},
        "active",
    )
    assert closing.new_value["campaign_incidents"] == {"open at start": 2, "reported during campaign": 1}


def test_sweep_closes_a_scheduled_campaign_whose_window_passed(campaigns: CampaignService, db: Connection, clock: ManualClock):
    created = campaigns.create_campaign(
        WAR_ROOM, definition(start_date="2026-06-02", end_date="2026-06-02", targets=[target()])
    )
    clock.set(at(5, 9))
    result = campaigns.advance_campaigns()
    assert (result.activated, result.closed, result.failed) == (1, 1, 0)
    closed = campaigns.campaign(WAR_ROOM, created.campaign_id)
    assert closed.status is CampaignStatus.CLOSED and closed.activated_at == at(5, 9)


# --- API and tasks ------------------------------------------------------------------------------


def test_api_creates_reports_errors_and_confirms(campaigns: CampaignService, db: Connection):
    caller = {"principal": WAR_ROOM}
    app = FastAPI()
    app.include_router(create_campaign_router(campaigns, current_principal=lambda: caller["principal"]))
    client = TestClient(app)

    bad = client.post("/campaigns", json=definition(targets=[]))
    assert bad.status_code == 422
    assert [e["field"] for e in bad.json()["detail"]["errors"]] == ["targets"]
    assert bad.json()["detail"]["submitted"]["name"] == "Winter pothole drive"
    ok = client.post("/campaigns", json=definition(scope=["JHB"], targets=[target("JHB")]))
    assert ok.status_code == 201 and ok.json()["status"] == "scheduled"
    campaign_id = ok.json()["campaign_id"]
    assert [c["campaign_id"] for c in client.get("/campaigns", params={"status": "scheduled"}).json()] == [campaign_id]

    caller["principal"] = JRA_MANAGER
    assert client.get(f"/campaigns/{campaign_id}").status_code == 200
    joined = client.post(f"/campaigns/{campaign_id}/participants/JRA")
    assert joined.status_code == 200 and joined.json()["confirmed_on"] == "2026-06-01"
    caller["principal"] = TSH_MANAGER
    refused = client.post(f"/campaigns/{campaign_id}/participants/TSH-ROADS")
    assert refused.status_code == 409 and refused.json()["detail"]["reason"] == "no Road_Segment in scope"
    assert client.get(f"/campaigns/{uuid4()}").status_code == 404


def test_tasks_register_beat_timers(campaigns: CampaignService):
    app = Celery("test-campaigns")
    tasks = CampaignTasks(app, campaigns)
    assert set(app.conf.beat_schedule) == {ADVANCE_CAMPAIGNS_TASK, DELIVER_NOTIFICATIONS_TASK}
    assert app.conf.beat_schedule[ADVANCE_CAMPAIGNS_TASK]["schedule"] == 60.0
    assert tasks.advance.name == ADVANCE_CAMPAIGNS_TASK
