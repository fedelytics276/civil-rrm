"""Baseline migration against a real PostgreSQL 16 + PostGIS 3 server.

The server comes from the shared ``postgis_server_url`` fixture (``roadfix_testing.postgis``):
a Testcontainers ``postgis/postgis:16-3.4`` container, or the server named by
``ROADFIX_TEST_DATABASE_URL``; the tests are skipped when neither is available. This module
creates its own throw-away database rather than using the shared ``postgis_url`` one, because
it downgrades and re-upgrades the schema. The database is dropped afterwards.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Connection, Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from roadfix_common.db import create_db_engine
from roadfix_db import alembic_config, downgrade, upgrade

BASELINE_TABLES = {
    "geographic_unit",
    "geographic_closure",
    "authority",
    "authority_config",
    "road_segment",
    "app_user",
    "user_role_binding",
    "contractor",
    "contractor_accreditation",
    "incident",
    "report",
    "audit_log",
}


@pytest.fixture(scope="module")
def migrated_url(postgis_server_url: URL) -> Iterator[str]:
    server = postgis_server_url
    name = f"roadfix_migration_test_{uuid.uuid4().hex[:12]}"
    admin = create_db_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = server.set(database=name).render_as_string(hide_password=False)
    try:
        upgrade(url)
        yield url
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="module")
def engine(migrated_url: str) -> Iterator[Engine]:
    eng = create_db_engine(migrated_url)
    yield eng
    eng.dispose()


@pytest.fixture
def conn(engine: Engine) -> Iterator[Connection]:
    """A connection whose work is rolled back after each test."""
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


def _rejects(conn: Connection, sql: str, constraint: str, **params: object) -> None:
    savepoint = conn.begin_nested()
    with pytest.raises(IntegrityError) as excinfo:
        conn.execute(text(sql), params)
    savepoint.rollback()
    assert constraint in str(excinfo.value.orig), str(excinfo.value.orig)


def _unit(conn: Connection, unit_id: str, level: str, parent: str | None, **extra: str) -> None:
    columns = {"id": unit_id, "name": unit_id, "level": level, "parent_id": parent, **extra}
    names = ", ".join(columns)
    values = ", ".join(f":{c}" for c in columns)
    conn.execute(text(f"INSERT INTO geographic_unit ({names}) VALUES ({values})"), columns)


def _square(x: float, y: float, size: float = 0.1) -> str:
    return (
        f"SRID=4326;MULTIPOLYGON((({x} {y},{x + size} {y},{x + size} {y + size},"
        f"{x} {y + size},{x} {y})))"
    )


@pytest.fixture
def hierarchy(conn: Connection) -> Connection:
    """National -> 2 Provinces; Gauteng holds a Metro, a District and a Local in that District."""
    _unit(conn, "ZA", "National", None)
    _unit(conn, "GP", "Province", "ZA")
    _unit(conn, "WC", "Province", "ZA")
    _unit(conn, "TSH", "Municipality", "GP", municipality_type="Metro")
    _unit(conn, "DC48", "Municipality", "GP", municipality_type="District")
    _unit(conn, "DC1", "Municipality", "WC", municipality_type="District")
    _unit(conn, "GT481", "Municipality", "GP", municipality_type="Local", district_id="DC48")
    for municipality in ("TSH", "GT481"):
        for area in ("Urban", "Rural"):
            _unit(conn, f"{municipality}-{area[0]}", "Settlement_Area", municipality, settlement_area=area)
    conn.execute(
        text("UPDATE geographic_unit SET boundary = ST_GeomFromEWKT(:b) WHERE id = 'TSH'"),
        {"b": _square(28.0, -25.8)},
    )
    conn.execute(text("INSERT INTO authority (id, name, authority_type) VALUES ('SANRAL', 'SANRAL', 'SANRAL')"))
    conn.execute(
        text(
            "INSERT INTO authority (id, name, authority_type, geographic_unit_id)"
            " VALUES ('TSH-RA', 'City of Tshwane Roads', 'metro road agency', 'TSH')"
        )
    )
    return conn


def test_upgrade_creates_baseline_tables_and_gist_indexes(engine: Engine) -> None:
    inspector = inspect(engine)
    assert BASELINE_TABLES <= set(inspector.get_table_names())
    with engine.connect() as conn:
        gist = set(
            conn.scalars(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND indexdef LIKE '%USING gist%'")
            )
        )
        version = conn.scalar(text("SELECT version_num FROM alembic_version"))
        postgis = conn.scalar(text("SELECT extversion FROM pg_extension WHERE extname = 'postgis'"))
    assert {
        "ix_geographic_unit_boundary",
        "ix_geographic_unit_urban_boundary",
        "ix_road_segment_geometry",
        "ix_road_segment_geography",
        "ix_incident_location",
        "ix_incident_open_location_geography",
        "ix_report_location",
    } <= gist
    assert version == ScriptDirectory.from_config(alembic_config()).get_current_head()
    assert postgis is not None and postgis.startswith("3.")


def test_valid_hierarchy_is_accepted(hierarchy: Connection) -> None:
    counts = dict(hierarchy.execute(text("SELECT level, count(*) FROM geographic_unit GROUP BY level")).all())
    assert counts == {"National": 1, "Province": 2, "Municipality": 4, "Settlement_Area": 4}


@pytest.mark.parametrize(
    ("sql", "constraint"),
    [
        # Requirement 1.1: one national node; parents are the level directly above.
        ("INSERT INTO geographic_unit (id, name, level) VALUES ('ZA2', 'x', 'National')", "uq_geographic_unit_single_national"),
        ("INSERT INTO geographic_unit (id, name, level) VALUES ('NC', 'x', 'Province')", "ck_geographic_unit_parent_presence"),
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id) VALUES ('NC', 'x', 'Province', 'GP')",
            "fk_geographic_unit_parent_level",
        ),
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, municipality_type)"
            " VALUES ('M1', 'x', 'Municipality', 'ZA', 'Metro')",
            "fk_geographic_unit_parent_level",
        ),
        # Requirement 1.2: exactly one Municipality_Type, and only on Municipalities.
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id) VALUES ('M1', 'x', 'Municipality', 'GP')",
            "ck_geographic_unit_one_municipality_type",
        ),
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, municipality_type)"
            " VALUES ('NC', 'x', 'Province', 'ZA', 'Metro')",
            "ck_geographic_unit_one_municipality_type",
        ),
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, municipality_type)"
            " VALUES ('M1', 'x', 'Municipality', 'GP', 'Township')",
            "ck_geographic_unit_municipality_type",
        ),
        # Requirement 1.3: a Local has one District, in the same Province.
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, municipality_type)"
            " VALUES ('GT482', 'x', 'Municipality', 'GP', 'Local')",
            "ck_geographic_unit_local_has_district",
        ),
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, municipality_type, district_id)"
            " VALUES ('GT482', 'x', 'Municipality', 'GP', 'Local', 'DC1')",
            "fk_geographic_unit_district_same_province",
        ),
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, municipality_type, district_id)"
            " VALUES ('GT482', 'x', 'Municipality', 'GP', 'Local', 'TSH')",
            "fk_geographic_unit_district_same_province",
        ),
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, municipality_type, district_id)"
            " VALUES ('M1', 'x', 'Municipality', 'GP', 'Metro', 'DC48')",
            "ck_geographic_unit_local_has_district",
        ),
        # Requirement 1.1: Settlement_Areas only under Metro/Local, at most one Urban and one Rural.
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, settlement_area)"
            " VALUES ('DC48-U', 'x', 'Settlement_Area', 'DC48', 'Urban')",
            "fk_geographic_unit_settlement_host",
        ),
        (
            "INSERT INTO geographic_unit (id, name, level, parent_id, settlement_area)"
            " VALUES ('TSH-U2', 'x', 'Settlement_Area', 'TSH', 'Urban')",
            "uq_geographic_unit_parent_id_settlement_area",
        ),
        ("UPDATE geographic_unit SET municipality_type = 'District' WHERE id = 'TSH'", "fk_geographic_unit_settlement_host"),
        ("UPDATE geographic_unit SET parent_id = 'WC' WHERE id = 'DC48'", "fk_geographic_unit_district_same_province"),
        (
            "UPDATE geographic_unit SET urban_boundary = ST_GeomFromEWKT('SRID=4326;POLYGON((0 0,1 0,1 1,0 0))')"
            " WHERE id = 'DC48'",
            "ck_geographic_unit_urban_boundary_owner",
        ),
        (
            "UPDATE geographic_unit SET boundary = ST_GeomFromEWKT('SRID=4326;LINESTRING(0 0,1 1)') WHERE id = 'TSH'",
            "ck_geographic_unit_boundary_polygonal",
        ),
    ],
)
def test_hierarchy_constraints_reject_invalid_nodes(hierarchy: Connection, sql: str, constraint: str) -> None:
    _rejects(hierarchy, sql, constraint)


def test_closure_rows_follow_depth_rule(hierarchy: Connection) -> None:
    hierarchy.execute(
        text(
            "INSERT INTO geographic_closure VALUES ('ZA', 'ZA', 0), ('ZA', 'GP', 1), ('GP', 'TSH', 1),"
            " ('ZA', 'TSH-U', 3), ('DC48', 'GT481', 1)"
        )
    )
    _rejects(hierarchy, "INSERT INTO geographic_closure VALUES ('GP', 'GP', 1)", "ck_geographic_closure_self_depth")
    _rejects(hierarchy, "INSERT INTO geographic_closure VALUES ('GP', 'TSH-U', 0)", "ck_geographic_closure_self_depth")
    hierarchy.execute(text("DELETE FROM geographic_unit WHERE id = 'TSH-U'"))
    assert hierarchy.scalar(text("SELECT count(*) FROM geographic_closure WHERE descendant_id = 'TSH-U'")) == 0


_SEGMENT = "SRID=4326;LINESTRING(28.05 -25.75, 28.06 -25.74)"


def test_road_segment_has_exactly_one_owner(hierarchy: Connection) -> None:
    insert = "INSERT INTO road_segment (id, owner_authority_id, geometry) VALUES (:id, :owner, ST_GeomFromEWKT(:g))"
    hierarchy.execute(text(insert), {"id": "N1-1", "owner": "SANRAL", "g": _SEGMENT})
    _rejects(hierarchy, insert, "owner_authority_id", id="N1-2", owner=None, g=_SEGMENT)
    _rejects(hierarchy, insert, "fk_road_segment_owner_authority_id_authority", id="N1-2", owner="NOPE", g=_SEGMENT)
    _rejects(
        hierarchy,
        insert,
        "ck_road_segment_geometry_linear",
        id="N1-2",
        owner="SANRAL",
        g="SRID=4326;POINT(28.05 -25.75)",
    )
    _rejects(hierarchy, "UPDATE road_segment SET owner_authority_id = NULL WHERE id = 'N1-1'", "owner_authority_id")
    _rejects(hierarchy, "DELETE FROM authority WHERE id = 'SANRAL'", "fk_road_segment_owner_authority_id_authority")
    hierarchy.execute(text("UPDATE road_segment SET owner_authority_id = 'TSH-RA' WHERE id = 'N1-1'"))
    owners = hierarchy.scalars(text("SELECT owner_authority_id FROM road_segment WHERE id = 'N1-1'")).all()
    assert owners == ["TSH-RA"]


_INCIDENT = (
    "INSERT INTO incident (location, province_id, municipality_id, settlement_area_id, is_unlocated, status,"
    " severity, rejection_reason) VALUES (ST_GeomFromEWKT('SRID=4326;POINT(28.05 -25.75)'), :p, :m, :s,"
    " :unlocated, :status, :severity, :reason)"
)


def _incident(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "p": "GP",
        "m": "TSH",
        "s": "TSH-U",
        "unlocated": False,
        "status": "received",
        "severity": None,
        "reason": None,
    }
    return values | overrides


def test_incident_assignment_and_status_constraints(hierarchy: Connection) -> None:
    hierarchy.execute(text(_INCIDENT), _incident())
    hierarchy.execute(text(_INCIDENT), _incident(m="GT481", s="GT481-R", status="verified", severity="High"))
    hierarchy.execute(text(_INCIDENT), _incident(p=None, m=None, s=None, unlocated=True))
    hierarchy.execute(text(_INCIDENT), _incident(status="rejected", reason="duplicate"))
    cases = [
        (_incident(s="GT481-U"), "fk_incident_settlement_area_in_municipality"),
        (_incident(p="WC"), "fk_incident_municipality_in_province"),
        (_incident(m="DC48", s="TSH-U"), "fk_incident_settlement_area_in_municipality"),
        (_incident(s=None), "ck_incident_assignment_complete"),
        (_incident(unlocated=True), "ck_incident_unlocated_unassigned"),
        (_incident(status="rejected"), "ck_incident_rejection_reason_presence"),
        (_incident(status="rejected", reason="other road defect"), "ck_incident_rejection_reason"),
        (_incident(severity="Extreme"), "ck_incident_severity"),
        (_incident(status="open"), "ck_incident_status"),
    ]
    for params, constraint in cases:
        _rejects(hierarchy, _INCIDENT, constraint, **params)


def test_incident_spatial_index_supports_metre_distance_queries(hierarchy: Connection) -> None:
    hierarchy.execute(text(_INCIDENT), _incident())
    near = hierarchy.scalar(
        text(
            "SELECT count(*) FROM incident WHERE status IN ('received', 'verified', 'assigned', 'scheduled')"
            " AND ST_DWithin(location::geography,"
            " ST_GeomFromEWKT('SRID=4326;POINT(28.0501 -25.75)')::geography, 15)"
        )
    )
    assert near == 1
    inside = hierarchy.scalar(
        text(
            "SELECT id FROM geographic_unit WHERE ST_Contains(boundary,"
            " ST_GeomFromEWKT('SRID=4326;POINT(28.05 -25.75)'))"
        )
    )
    assert inside == "TSH"


def test_report_role_contractor_and_config_constraints(hierarchy: Connection) -> None:
    report = (
        # location_source is required from revision 0005 (Reporting_Service).
        "INSERT INTO report (reference_number, channel, location, location_source, description, submitted_at)"
        " VALUES (:ref, :channel, ST_GeomFromEWKT('SRID=4326;POINT(28.05 -25.75)'), 'shared through channel', :d, now())"
    )
    hierarchy.execute(text(report), {"ref": "RF-1", "channel": "USSD", "d": "x" * 500})
    _rejects(hierarchy, report, "uq_report_reference_number", ref="RF-1", channel="USSD", d=None)
    _rejects(hierarchy, report, "ck_report_channel", ref="RF-2", channel="fax", d=None)
    _rejects(hierarchy, report, "ck_report_description_length", ref="RF-2", channel="USSD", d="x" * 501)

    user_id = hierarchy.scalar(text("INSERT INTO app_user (subject) VALUES ('kc|1') RETURNING id"))
    contractor_id = hierarchy.scalar(text("INSERT INTO contractor (name) VALUES ('Patchers') RETURNING id"))
    binding = (
        "INSERT INTO user_role_binding (user_id, role, authority_id, contractor_id) VALUES (:u, :role, :a, :c)"
    )
    hierarchy.execute(text(binding), {"u": user_id, "role": "triage_officer", "a": "TSH-RA", "c": None})
    hierarchy.execute(text(binding), {"u": user_id, "role": "auditor", "a": None, "c": None})
    _rejects(hierarchy, binding, "uq_user_role_binding_user_role_scope", u=user_id, role="auditor", a=None, c=None)
    _rejects(hierarchy, binding, "ck_user_role_binding_authority_scoped_role", u=user_id, role="roads_manager", a=None, c=None)
    _rejects(hierarchy, binding, "ck_user_role_binding_contractor_role", u=user_id, role="contractor", a=None, c=None)
    _rejects(hierarchy, binding, "ck_user_role_binding_role", u=user_id, role="superuser", a=None, c=None)
    hierarchy.execute(text(binding), {"u": user_id, "role": "contractor", "a": None, "c": contractor_id})

    _rejects(
        hierarchy,
        "INSERT INTO contractor_accreditation (contractor_id, reference, accredited_on, expires_on)"
        " VALUES (:c, 'CIDB-1', '2026-01-01', '2025-12-31')",
        "ck_contractor_accreditation_expiry_after_start",
        c=contractor_id,
    )
    _rejects(hierarchy, "INSERT INTO contractor (name, is_in_house) VALUES ('Crew A', true)", "ck_contractor_in_house_authority")

    hierarchy.execute(text("INSERT INTO authority_config (authority_id, merge_distance_m) VALUES ('TSH-RA', 15)"))
    for column, value, constraint in [
        ("acknowledgement_sla_hours", 721, "ck_authority_config_acknowledgement_sla_range"),
        ("repair_sla_critical_hours", 8761, "ck_authority_config_repair_sla_critical_range"),
        ("merge_distance_m", 0.5, "ck_authority_config_merge_distance_range"),
        ("inspection_sample_rate_pct", 100.5, "ck_authority_config_inspection_sample_rate_range"),
        ("warranty_period_months", 61, "ck_authority_config_warranty_period_range"),
    ]:
        _rejects(
            hierarchy,
            f"UPDATE authority_config SET {column} = :v WHERE authority_id = 'TSH-RA'",
            constraint,
            v=value,
        )


def test_audit_log_shape(hierarchy: Connection) -> None:
    insert = (
        "INSERT INTO audit_log (occurred_at, actor, action_type, record_type, record_id, previous_value,"
        " new_value, prev_hash, entry_hash) VALUES ('2026-03-01 10:15:30.6+02', 'dedup', 'create', 'incident',"
        " 'i-1', NULL, '{\"status\": \"received\"}', :prev, :entry)"
    )
    genesis, first, second = bytes(32), b"\x01" * 32, b"\x02" * 32
    hierarchy.execute(text(insert), {"prev": genesis, "entry": first})
    stored = hierarchy.scalar(
        text("SELECT to_char(occurred_at AT TIME ZONE 'Africa/Johannesburg', 'YYYY-MM-DD HH24:MI:SS.US') FROM audit_log")
    )
    assert stored == "2026-03-01 10:15:31.000000"  # held to the second
    _rejects(hierarchy, insert, "uq_audit_log_prev_hash", prev=genesis, entry=second)
    _rejects(hierarchy, insert, "ck_audit_log_entry_hash_sha256", prev=first, entry=b"\x02" * 31)
    referencing = hierarchy.scalar(
        text("SELECT count(*) FROM pg_constraint WHERE contype = 'f' AND (conrelid = 'audit_log'::regclass OR confrelid = 'audit_log'::regclass)")
    )
    assert referencing == 0


def test_downgrade_to_base_and_upgrade_again(migrated_url: str, engine: Engine) -> None:
    downgrade(migrated_url, "base")
    remaining = set(inspect(engine).get_table_names())
    assert remaining.isdisjoint(BASELINE_TABLES)
    upgrade(migrated_url)
    assert BASELINE_TABLES <= set(inspect(engine).get_table_names())
