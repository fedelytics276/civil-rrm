"""Risk_Engine on PostGIS (Requirements 9.1, 9.2, 9.4, 9.7).

Authority ``JRA`` owns Road_Segment ``M1`` (AADT 10,000, class R2, 60 km/h). A verified High
Incident lies on ``M1``. A school dataset covers the area and has a school about 200 m away; a
freight route dataset covers the area with a route about 2 km away; there is no clinic data,
so the clinic factor is missing. With the Platform default weights:
Severity 40 * 3/4 + traffic 15 * 1/2 + class 10 * 4/5 + speed 10 * 1/2 + school 8 = 58.5 -> 59.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from celery import Celery
from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.config import AuthorityConfigService, RiskFactor
from roadfix_common.domain import IncidentStatus, Role
from roadfix_common.events import (
    IncidentStatusChanged,
    InMemoryStatusChangeBus,
    StatusChangeCause,
)
from roadfix_risk import RISK_ACTOR, RiskEngine
from roadfix_risk.tasks import RECALCULATE_STALE_TASK, RiskTasks
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
POINT = (28.1, -26.2)
M_PER_DEG_LAT = 111_320.0
ROAD = {"traffic_volume_aadt": 10_000, "road_class": "R2", "speed_limit_kmh": 60}


def _north(metres: float) -> float:
    return POINT[1] + metres / M_PER_DEG_LAT


def _east(metres: float) -> float:
    return POINT[0] + metres / (M_PER_DEG_LAT * math.cos(math.radians(POINT[1])))


def _box(half_m: float) -> dict[str, Any]:
    w, e, s, n = _east(-half_m), _east(half_m), _north(-half_m), _north(half_m)
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def audit(clock: ManualClock) -> AuditLog:
    return AuditLog(clock)


@pytest.fixture
def engine(factory: sessionmaker[Session], audit: AuditLog) -> RiskEngine:
    return RiskEngine(factory, audit)


@pytest.fixture
def config(factory: sessionmaker[Session], audit: AuditLog) -> AuthorityConfigService:
    return AuthorityConfigService(factory, AccessControl(factory, audit))


def add_dataset(db: Connection, dataset_id: str, kind: str, coverage: dict[str, Any]) -> None:
    db.execute(
        text(
            "INSERT INTO proximity_dataset (id, kind, name, coverage)"
            " VALUES (:id, :kind, :id, ST_SetSRID(ST_GeomFromGeoJSON(:coverage), 4326))"
        ),
        {"id": dataset_id, "kind": kind, "coverage": json.dumps(coverage)},
    )


def add_feature(db: Connection, dataset_id: str, kind: str, geometry: dict[str, Any]) -> None:
    db.execute(
        text(
            "INSERT INTO proximity_feature (dataset_id, kind, geometry)"
            " VALUES (:dataset, :kind, ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326))"
        ),
        {"dataset": dataset_id, "kind": kind, "geometry": json.dumps(geometry)},
    )


def insert_incident(db: Connection, *, authority: str | None, segment: str | None, status: str = "verified") -> UUID:
    new_id = uuid4()
    db.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, authority_id, road_segment_id,"
            " created_at, updated_at, verified_at)"
            " VALUES (:id, :status, 'High', ST_SetSRID(ST_MakePoint(:x, :y), 4326), :authority, :segment,"
            " :at, :at, :at)"
        ),
        {"id": new_id, "status": status, "x": POINT[0], "y": POINT[1], "authority": authority,
         "segment": segment, "at": START},
    )
    return new_id


@pytest.fixture
def incident_id(db_connection: Connection, config: AuthorityConfigService) -> UUID:
    db = db_connection
    db.execute(text("INSERT INTO authority (id, name, authority_type) VALUES ('JRA', 'JRA', 'metro road agency')"))
    config.save(ADMIN, "JRA", {"acknowledgement_sla_hours": 24, "repair_sla_low_hours": 2_160})
    line = {"type": "LineString", "coordinates": [[POINT[0], _north(-100)], [POINT[0], _north(100)]]}
    db.execute(
        text(
            "INSERT INTO road_segment (id, owner_authority_id, geometry, properties)"
            " VALUES ('M1', 'JRA', ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326), CAST(:properties AS jsonb))"
        ),
        {"geometry": json.dumps(line), "properties": json.dumps(ROAD)},
    )
    add_dataset(db, "schools-gp", "school", _box(10_000))
    add_feature(db, "schools-gp", "school", {"type": "Point", "coordinates": [_east(200), POINT[1]]})
    add_dataset(db, "freight-gp", "freight route", _box(10_000))
    route = {"type": "LineString", "coordinates": [[_east(2_000), _north(-500)], [_east(2_000), _north(500)]]}
    add_feature(db, "freight-gp", "freight route", route)
    return insert_incident(db, authority="JRA", segment="M1")


def stored(db: Connection, incident_id: UUID) -> Any:
    return db.execute(
        text(
            "SELECT risk_score, risk_partial, risk_missing_factors, risk_calculated_at, risk_stale_since"
            " FROM incident WHERE id = :id"
        ),
        {"id": incident_id},
    ).one()


def risk_audit(db: Connection, incident_id: UUID) -> list[tuple[Any, Any]]:
    rows = db.execute(
        text("SELECT previous_value, new_value FROM audit_log WHERE actor = :actor AND record_id = :id ORDER BY id"),
        {"actor": RISK_ACTOR, "id": str(incident_id)},
    ).all()
    return [(r.previous_value["risk_score"], r.new_value["risk_score"]) for r in rows]


def test_verified_incident_is_scored_partial_and_audited(
    engine: RiskEngine, db_connection: Connection, incident_id: UUID
):
    assert stored(db_connection, incident_id).risk_stale_since is not None  # marked on insert as verified
    result = engine.recalculate_stale()
    assert (result.recalculated, result.changed) == (1, 1)
    row = stored(db_connection, incident_id)
    assert (row.risk_score, row.risk_partial, row.risk_missing_factors) == (59, True, ["proximity_clinics"])
    assert (row.risk_calculated_at, row.risk_stale_since) == (START, None)
    assert risk_audit(db_connection, incident_id) == [(None, 59)]
    # Nothing changed: the next sweep has nothing to do and a recalculation writes nothing.
    assert engine.recalculate_stale().recalculated == 0
    assert engine.calculate(incident_id).changed is False
    assert risk_audit(db_connection, incident_id) == [(None, 59)]


def test_input_changes_are_recalculated_with_previous_and_new_score(
    engine: RiskEngine, db_connection: Connection, incident_id: UUID
):
    db = db_connection
    engine.recalculate_stale()
    # A linked Report recording vehicle damage: + 5 * 1/3 -> 60.17 -> 60.
    db.execute(
        text(
            "INSERT INTO report (reference_number, incident_id, channel, location, location_source, submitted_at,"
            " damage_or_accident) VALUES ('RF-1', :id, 'mobile app', ST_SetSRID(ST_MakePoint(:x, :y), 4326),"
            " 'device GPS', :at, true)"
        ),
        {"id": incident_id, "x": POINT[0], "y": POINT[1], "at": START},
    )
    assert stored(db, incident_id).risk_stale_since is not None
    assert engine.recalculate_stale().changed == 1
    assert stored(db, incident_id).risk_score == 60
    # Clinic data arrives with a clinic 400 m away: no longer partial, + 7 -> 67.17 -> 67.
    add_dataset(db, "clinics-gp", "clinic", _box(10_000))
    add_feature(db, "clinics-gp", "clinic", {"type": "Point", "coordinates": [POINT[0], _north(400)]})
    engine.recalculate_stale()
    row = stored(db, incident_id)
    assert (row.risk_score, row.risk_partial, row.risk_missing_factors) == (67, False, [])
    # Road attributes removed from the Road_Segment: - 20.5 -> 46.67 -> 47, partial.
    db.execute(text("UPDATE road_segment SET properties = '{}'::jsonb WHERE id = 'M1'"))
    engine.recalculate_stale()
    row = stored(db, incident_id)
    assert row.risk_missing_factors == ["traffic_volume", "road_class", "speed_limit"]
    assert (row.risk_score, row.risk_partial) == (47, True)
    # A Severity change is an input change too: Critical adds 40 * 1/4 -> 56.67 -> 57.
    db.execute(text("UPDATE incident SET severity = 'Critical' WHERE id = :id"), {"id": incident_id})
    engine.recalculate_stale()
    assert stored(db, incident_id).risk_score == 57
    assert risk_audit(db, incident_id) == [(None, 59), (59, 60), (60, 67), (67, 47), (47, 57)]


def test_weight_and_distance_changes_recalculate(
    engine: RiskEngine, config: AuthorityConfigService, db_connection: Connection, incident_id: UUID
):
    engine.recalculate_stale()
    weights = {f.value: 0 for f in RiskFactor} | {"severity": 50, "proximity_schools": 50}
    config.save(ADMIN, "JRA", {"risk_weights": weights})
    assert stored(db_connection, incident_id).risk_stale_since is not None
    engine.recalculate_stale()
    # (50 * 3/4 + 50 * 1) / 100 -> 87.5 -> 88; clinic data is still missing.
    assert stored(db_connection, incident_id).risk_score == 88
    # A 100 m proximity distance leaves the school 200 m away out of range: 37.5 -> 38.
    config.save(ADMIN, "JRA", {"proximity_distance_m": 100})
    engine.recalculate_stale()
    assert stored(db_connection, incident_id).risk_score == 38
    assert risk_audit(db_connection, incident_id) == [(None, 59), (59, 88), (88, 38)]


def test_status_event_scores_unrouted_incident_with_platform_defaults(
    engine: RiskEngine, db_connection: Connection, incident_id: UUID, clock: ManualClock
):
    db = db_connection
    other = insert_incident(db, authority=None, segment=None)
    bus = InMemoryStatusChangeBus()
    RiskTasks(Celery("risk-test"), engine).subscribe(bus)
    bus.publish(
        IncidentStatusChanged(
            incident_id=other,
            previous_status=IncidentStatus.RECEIVED,
            new_status=IncidentStatus.VERIFIED,
            changed_at=clock.now(),
            actor="to-JRA",
            cause=StatusChangeCause.VERIFIED,
            audit_entry_id=1,
        )
    )
    # No Road_Segment: traffic, class and speed missing. 30 + school 8 = 38 (defaults, no Authority).
    row = stored(db, other)
    assert (row.risk_score, row.risk_stale_since) == (38, None)
    assert row.risk_missing_factors == ["traffic_volume", "road_class", "speed_limit", "proximity_clinics"]
    # A repaired Incident is no longer scored; its last score is kept.
    db.execute(text("UPDATE incident SET status = 'repaired' WHERE id = :id"), {"id": other})
    db.execute(text("UPDATE road_segment SET properties = '{}'::jsonb WHERE id = 'M1'"))
    assert stored(db, other).risk_stale_since is None
    assert engine.calculate(other).scored is False
    assert stored(db, other).risk_score == 38


def test_received_incident_is_not_scored(engine: RiskEngine, db_connection: Connection, incident_id: UUID):
    received = insert_incident(db_connection, authority="JRA", segment="M1", status="received")
    assert stored(db_connection, received).risk_stale_since is None
    assert engine.calculate(received).scored is False
    assert stored(db_connection, received).risk_score is None


def test_beat_timer_runs_the_sweep(engine: RiskEngine, db_connection: Connection, incident_id: UUID):
    app = Celery("risk-test")
    app.conf.task_always_eager = True
    tasks = RiskTasks(app, engine)
    assert app.conf.beat_schedule[RECALCULATE_STALE_TASK]["schedule"] == 60
    assert tasks.recalculate_stale.delay().get() == {"recalculated": 1, "changed": 1}
    with pytest.raises(ValueError):
        RiskTasks(Celery("risk-test"), engine, interval=timedelta(minutes=15))
