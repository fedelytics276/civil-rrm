"""Baseline schema for the RoadFix SA operational store.

Tables: Geographic_Hierarchy (geographic_unit, geographic_closure), authority, authority_config,
road_segment (Road_Ownership_Map), app_user, user_role_binding, contractor,
contractor_accreditation, incident, report and audit_log.

Revision ID: 0001
Revises:
Create Date: 2026-12-12

Integrity rules enforced by the database (defence in depth behind service validation):

* Geographic_Hierarchy (Requirements 1.1-1.3). Every non-national node has exactly one parent
  of the level directly above it; a Settlement_Area's parent is a Metro or Local Municipality;
  each Municipality has exactly one Municipality_Type; each Local Municipality has exactly one
  parent District Municipality in the same Province; there is at most one national node and at
  most one Urban and one Rural Settlement_Area per Municipality. The cross-row rules use
  composite foreign keys against generated discriminator columns, so no triggers are needed.
  Whole-load completeness (exactly 9 Provinces, both Urban and Rural present) is checked by the
  Geographic_Hierarchy load validator, which rejects the entire load (Requirement 1.9).
* Road_Ownership_Map (Requirement 6.1). ``road_segment.owner_authority_id`` is a single NOT NULL
  foreign key, so every Road_Segment has exactly one owning Authority; deleting an Authority
  that still owns segments is refused.
* Incident geographic assignment (Requirements 1.4, 1.5). Province, Municipality and
  Settlement_Area are all set or all empty, form one consistent chain in the hierarchy, and are
  empty while the Incident is flagged unlocated.
* Audit_Log (Requirement 16.4). The table has no foreign keys and nothing references it, so
  deleting a domain record never cascades into or is blocked by audit entries. The hash-chain
  columns are here; the append-only and 5-year retention triggers belong to the Audit_Log
  library migration.

Spatial columns are WGS84 (EPSG:4326) with GiST indexes. Point and line columns used for metre
distance queries (dedup merge distance, 30 m routing match) also get a GiST index on the
``::geography`` cast so ``ST_DWithin(geom::geography, ..., metres)`` is index-assisted.

Enumerated columns are ``text`` with CHECK constraints whose values come from
``roadfix_common.domain.enums``. Changing an enum later needs a new migration that replaces
the matching CHECK constraint.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from roadfix_common.db import wgs84_geometry
from roadfix_common.domain.enums import (
    INCIDENT_REJECTION_REASONS,
    OPEN_INCIDENT_STATUSES,
    AuthorityType,
    GeographicLevel,
    IncidentStatus,
    MunicipalityType,
    RejectionReason,
    ReportChannel,
    Role,
    SettlementArea,
    Severity,
)

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SHA256_BYTES = 32

# Roles whose users are limited to one Authority's records (Requirement 17.2).
AUTHORITY_SCOPED_ROLES = (Role.TRIAGE_OFFICER, Role.ROADS_MANAGER)

NATIONAL = GeographicLevel.NATIONAL.value
PROVINCE = GeographicLevel.PROVINCE.value
MUNICIPALITY = GeographicLevel.MUNICIPALITY.value
SETTLEMENT = GeographicLevel.SETTLEMENT_AREA.value
METRO = MunicipalityType.METRO.value
DISTRICT = MunicipalityType.DISTRICT.value
LOCAL = MunicipalityType.LOCAL.value


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Iterable[str]) -> str:
    """``column IN ('a', 'b')``; values keep their enum declaration order."""
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def _ordered(members: Iterable[str], enum: Iterable[str]) -> list[str]:
    """Members of a frozenset in the enum's declaration order, for deterministic DDL."""
    wanted = set(members)
    return [m for m in enum if m in wanted]


def _length(column: str, low: int, high: int) -> str:
    return f"char_length({column}) BETWEEN {low} AND {high}"


def _created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _updated_at() -> sa.Column:
    return sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _uuid_pk() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _properties() -> sa.Column:
    """Feature properties kept for lossless GeoJSON round-trips (Requirement 7.7)."""
    return sa.Column(
        "properties",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    )


def _gist(name: str, table: str, expression: str, where: str | None = None) -> None:
    clause = f" WHERE {where}" if where else ""
    op.execute(f"CREATE INDEX {name} ON {table} USING gist ({expression}){clause}")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")

    _create_geographic_unit()
    _create_geographic_closure()
    _create_authority()
    _create_authority_config()
    _create_road_segment()
    _create_app_user()
    _create_contractor()
    _create_user_role_binding()
    _create_incident()
    _create_report()
    _create_audit_log()


def downgrade() -> None:
    # The postgis extension is left installed: other database objects may depend on it.
    for table in (
        "audit_log",
        "report",
        "incident",
        "user_role_binding",
        "contractor_accreditation",
        "contractor",
        "app_user",
        "road_segment",
        "authority_config",
        "authority",
        "geographic_closure",
        "geographic_unit",
    ):
        op.drop_table(table)


# --- Geographic_Hierarchy (Requirement 1) -------------------------------------------------


def _create_geographic_unit() -> None:
    hierarchy_fk = {"deferrable": True, "initially": "IMMEDIATE"}
    op.create_table(
        "geographic_unit",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.Text(), nullable=True),
        sa.Column("municipality_type", sa.Text(), nullable=True),
        sa.Column("district_id", sa.Text(), nullable=True),
        sa.Column("settlement_area", sa.Text(), nullable=True),
        sa.Column("boundary", wgs84_geometry("GEOMETRY"), nullable=True),
        sa.Column("urban_boundary", wgs84_geometry("GEOMETRY"), nullable=True),
        _properties(),
        # Generated discriminators that let composite foreign keys check the parent's level
        # and type. Writers never set them.
        sa.Column(
            "parent_level",
            sa.Text(),
            sa.Computed(
                f"CASE level WHEN {_literal(PROVINCE)} THEN {_literal(NATIONAL)}"
                f" WHEN {_literal(MUNICIPALITY)} THEN {_literal(PROVINCE)}"
                f" WHEN {_literal(SETTLEMENT)} THEN {_literal(MUNICIPALITY)} END",
                persisted=True,
            ),
        ),
        sa.Column(
            "hosts_settlement_areas",
            sa.Boolean(),
            sa.Computed(_in("municipality_type", (METRO, LOCAL)), persisted=True),
        ),
        sa.Column(
            "needs_settlement_host",
            sa.Boolean(),
            sa.Computed(f"CASE WHEN level = {_literal(SETTLEMENT)} THEN true END", persisted=True),
        ),
        sa.Column(
            "district_type",
            sa.Text(),
            sa.Computed(
                f"CASE WHEN municipality_type = {_literal(LOCAL)} THEN {_literal(DISTRICT)} END",
                persisted=True,
            ),
        ),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(_length("id", 1, 100), name="id_length"),
        sa.CheckConstraint(_length("name", 1, 200), name="name_length"),
        sa.CheckConstraint(_in("level", GeographicLevel), name="level"),
        sa.CheckConstraint(_in("municipality_type", MunicipalityType), name="municipality_type"),
        sa.CheckConstraint(_in("settlement_area", SettlementArea), name="settlement_area"),
        # Only the national node has no parent (Requirement 1.1).
        sa.CheckConstraint(f"(level = {_literal(NATIONAL)}) = (parent_id IS NULL)", name="parent_presence"),
        # Exactly one Municipality_Type per Municipality, and none on other levels (Requirement 1.2).
        sa.CheckConstraint(
            f"(level = {_literal(MUNICIPALITY)}) = (municipality_type IS NOT NULL)",
            name="one_municipality_type",
        ),
        sa.CheckConstraint(
            f"(level = {_literal(SETTLEMENT)}) = (settlement_area IS NOT NULL)",
            name="settlement_area_presence",
        ),
        # A Local Municipality, and only a Local Municipality, names its District (Requirement 1.3).
        sa.CheckConstraint(
            f"(municipality_type IS NOT DISTINCT FROM {_literal(LOCAL)}) = (district_id IS NOT NULL)",
            name="local_has_district",
        ),
        sa.CheckConstraint(
            f"urban_boundary IS NULL OR {_in('municipality_type', (METRO, LOCAL))}",
            name="urban_boundary_owner",
        ),
        sa.CheckConstraint(
            "boundary IS NULL OR GeometryType(boundary) IN ('POLYGON', 'MULTIPOLYGON')",
            name="boundary_polygonal",
        ),
        sa.CheckConstraint(
            "urban_boundary IS NULL OR GeometryType(urban_boundary) IN ('POLYGON', 'MULTIPOLYGON')",
            name="urban_boundary_polygonal",
        ),
        sa.CheckConstraint("jsonb_typeof(properties) = 'object'", name="properties_object"),
        # Targets for the composite foreign keys below and on incident.
        sa.UniqueConstraint("id", "level", name=op.f("uq_geographic_unit_id_level")),
        sa.UniqueConstraint("id", "parent_id", name=op.f("uq_geographic_unit_id_parent_id")),
        sa.UniqueConstraint(
            "id", "parent_id", "municipality_type", name=op.f("uq_geographic_unit_id_parent_id_municipality_type")
        ),
        sa.UniqueConstraint("id", "hosts_settlement_areas", name=op.f("uq_geographic_unit_id_hosts_settlement_areas")),
        # At most one Urban and one Rural Settlement_Area per Municipality (Requirement 1.1).
        sa.UniqueConstraint("parent_id", "settlement_area", name=op.f("uq_geographic_unit_parent_id_settlement_area")),
        # Parent is the level directly above: Province -> National, Municipality -> Province,
        # Settlement_Area -> Municipality.
        sa.ForeignKeyConstraint(
            ["parent_id", "parent_level"],
            ["geographic_unit.id", "geographic_unit.level"],
            name=op.f("fk_geographic_unit_parent_level"),
            **hierarchy_fk,
        ),
        # A Settlement_Area's parent is a Metro or Local Municipality.
        sa.ForeignKeyConstraint(
            ["parent_id", "needs_settlement_host"],
            ["geographic_unit.id", "geographic_unit.hosts_settlement_areas"],
            name=op.f("fk_geographic_unit_settlement_host"),
            **hierarchy_fk,
        ),
        # A Local Municipality's District is a District Municipality of the same Province.
        sa.ForeignKeyConstraint(
            ["district_id", "parent_id", "district_type"],
            ["geographic_unit.id", "geographic_unit.parent_id", "geographic_unit.municipality_type"],
            name=op.f("fk_geographic_unit_district_same_province"),
            **hierarchy_fk,
        ),
    )
    op.create_index(
        op.f("uq_geographic_unit_single_national"),
        "geographic_unit",
        ["level"],
        unique=True,
        postgresql_where=sa.text(f"level = {_literal(NATIONAL)}"),
    )
    op.create_index(op.f("ix_geographic_unit_parent_id"), "geographic_unit", ["parent_id"])
    op.create_index(op.f("ix_geographic_unit_district_id"), "geographic_unit", ["district_id"])
    _gist("ix_geographic_unit_boundary", "geographic_unit", "boundary")
    _gist("ix_geographic_unit_urban_boundary", "geographic_unit", "urban_boundary")


def _create_geographic_closure() -> None:
    """Ancestor/descendant pairs for subtree roll-ups (design: Roll-up aggregation model).

    Holds the Province tree and the District -> Local Municipality membership; one row per
    pair, with ``depth`` the shortest path length (0 for the node itself).
    """
    op.create_table(
        "geographic_closure",
        sa.Column("ancestor_id", sa.Text(), nullable=False),
        sa.Column("descendant_id", sa.Text(), nullable=False),
        sa.Column("depth", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("ancestor_id", "descendant_id", name=op.f("pk_geographic_closure")),
        sa.ForeignKeyConstraint(
            ["ancestor_id"],
            ["geographic_unit.id"],
            name=op.f("fk_geographic_closure_ancestor_id_geographic_unit"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["descendant_id"],
            ["geographic_unit.id"],
            name=op.f("fk_geographic_closure_descendant_id_geographic_unit"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("depth BETWEEN 0 AND 3", name="depth_range"),
        sa.CheckConstraint("(depth = 0) = (ancestor_id = descendant_id)", name="self_depth"),
    )
    op.create_index(
        op.f("ix_geographic_closure_descendant_id"), "geographic_closure", ["descendant_id", "ancestor_id"]
    )


# --- Authorities, configuration and Road_Ownership_Map -------------------------------------


def _create_authority() -> None:
    op.create_table(
        "authority",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        sa.Column("authority_type", sa.Text(), nullable=False),
        sa.Column(
            "geographic_unit_id",
            sa.Text(),
            sa.ForeignKey("geographic_unit.id", ondelete="RESTRICT"),
            nullable=True,
            comment="Jurisdiction: the nation, a Province or a Municipality",
        ),
        _created_at(),
        sa.CheckConstraint(_length("id", 1, 100), name="id_length"),
        sa.CheckConstraint(_length("name", 1, 200), name="name_length"),
        sa.CheckConstraint(_in("authority_type", AuthorityType), name="authority_type"),
    )


def _create_authority_config() -> None:
    """Per-Authority values of Requirement 18.1; NULL means the Platform default applies (18.6).

    Allowed ranges are those of Requirement 18.3.
    """
    repair_sla = [sa.Column(f"repair_sla_{s.value.lower()}_hours", sa.Integer(), nullable=True) for s in Severity]
    op.create_table(
        "authority_config",
        sa.Column(
            "authority_id",
            sa.Text(),
            sa.ForeignKey("authority.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("acknowledgement_sla_hours", sa.Integer(), nullable=True),
        *repair_sla,
        sa.Column("merge_distance_m", sa.Numeric(6, 2), nullable=True),
        sa.Column("inspection_sample_rate_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("warranty_period_months", sa.Integer(), nullable=True),
        sa.Column("risk_weights", postgresql.JSONB(), nullable=True),
        _updated_at(),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.CheckConstraint("acknowledgement_sla_hours BETWEEN 1 AND 720", name="acknowledgement_sla_range"),
        *[
            sa.CheckConstraint(
                f"repair_sla_{s.value.lower()}_hours BETWEEN 1 AND 8760",
                name=f"repair_sla_{s.value.lower()}_range",
            )
            for s in Severity
        ],
        sa.CheckConstraint("merge_distance_m BETWEEN 1 AND 100", name="merge_distance_range"),
        sa.CheckConstraint("inspection_sample_rate_pct BETWEEN 0 AND 100", name="inspection_sample_rate_range"),
        sa.CheckConstraint("warranty_period_months BETWEEN 1 AND 60", name="warranty_period_range"),
        sa.CheckConstraint("jsonb_typeof(risk_weights) = 'object'", name="risk_weights_object"),
    )


def _create_road_segment() -> None:
    op.create_table(
        "road_segment",
        sa.Column("id", sa.Text(), primary_key=True),
        # Exactly one owning Authority per Road_Segment (Requirement 6.1): a single, required
        # reference that cannot be left dangling.
        sa.Column(
            "owner_authority_id",
            sa.Text(),
            sa.ForeignKey("authority.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("geometry", wgs84_geometry("GEOMETRY"), nullable=False),
        _properties(),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(_length("id", 1, 100), name="id_length"),
        sa.CheckConstraint("GeometryType(geometry) IN ('LINESTRING', 'MULTILINESTRING')", name="geometry_linear"),
        sa.CheckConstraint("jsonb_typeof(properties) = 'object'", name="properties_object"),
    )
    op.create_index(op.f("ix_road_segment_owner_authority_id"), "road_segment", ["owner_authority_id"])
    _gist("ix_road_segment_geometry", "road_segment", "geometry")
    _gist("ix_road_segment_geography", "road_segment", "(geometry::geography)")


# --- Users, roles and Contractors ----------------------------------------------------------


def _create_app_user() -> None:
    op.create_table(
        "app_user",
        _uuid_pk(),
        sa.Column("subject", sa.Text(), nullable=False, unique=True, comment="OIDC subject identifier"),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        _created_at(),
        sa.CheckConstraint(_length("subject", 1, 255), name="subject_length"),
    )


def _create_contractor() -> None:
    op.create_table(
        "contractor",
        _uuid_pk(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("registration_number", sa.Text(), nullable=True, unique=True),
        sa.Column("is_in_house", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "authority_id",
            sa.Text(),
            sa.ForeignKey("authority.id", ondelete="RESTRICT"),
            nullable=True,
            comment="Owning Authority of an in-house team",
        ),
        _created_at(),
        sa.CheckConstraint(_length("name", 1, 200), name="name_length"),
        sa.CheckConstraint("is_in_house = (authority_id IS NOT NULL)", name="in_house_authority"),
    )
    op.create_table(
        "contractor_accreditation",
        _uuid_pk(),
        sa.Column(
            "contractor_id",
            sa.Uuid(),
            sa.ForeignKey("contractor.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reference", sa.Text(), nullable=False),
        sa.Column("accredited_on", sa.Date(), nullable=False),
        sa.Column("expires_on", sa.Date(), nullable=False),
        _created_at(),
        sa.CheckConstraint(_length("reference", 1, 100), name="reference_length"),
        sa.CheckConstraint("expires_on >= accredited_on", name="expiry_after_start"),
        sa.UniqueConstraint("contractor_id", "reference", name=op.f("uq_contractor_accreditation_contractor_id_reference")),
    )
    # Accreditation check on Work_Order assignment (Requirement 10.2) reads the latest expiry.
    op.create_index(
        op.f("ix_contractor_accreditation_contractor_id_expires_on"),
        "contractor_accreditation",
        ["contractor_id", "expires_on"],
    )


def _create_user_role_binding() -> None:
    op.create_table(
        "user_role_binding",
        _uuid_pk(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("contractor_id", sa.Uuid(), sa.ForeignKey("contractor.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("granted_by", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("role", Role), name="role"),
        # Triage_Officers and Roads_Managers act for exactly one Authority (Requirement 17.2).
        sa.CheckConstraint(
            f"NOT ({_in('role', AUTHORITY_SCOPED_ROLES)}) OR authority_id IS NOT NULL",
            name="authority_scoped_role",
        ),
        # A Contractor user is bound to the Contractor whose Work_Orders it may see (17.1).
        sa.CheckConstraint(
            f"(role = {_literal(Role.CONTRACTOR.value)}) = (contractor_id IS NOT NULL)",
            name="contractor_role",
        ),
        sa.UniqueConstraint(
            "user_id",
            "role",
            "authority_id",
            "contractor_id",
            name=op.f("uq_user_role_binding_user_role_scope"),
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(op.f("ix_user_role_binding_authority_id"), "user_role_binding", ["authority_id"])


# --- Incidents and Reports -----------------------------------------------------------------


def _create_incident() -> None:
    open_statuses = _ordered(OPEN_INCIDENT_STATUSES, IncidentStatus)
    op.create_table(
        "incident",
        _uuid_pk(),
        sa.Column("status", sa.Text(), nullable=False, server_default=IncidentStatus.RECEIVED.value),
        sa.Column("severity", sa.Text(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        # GPS location of the first Report (Requirement 5.1).
        sa.Column("location", wgs84_geometry("POINT"), nullable=False),
        # Geographic assignment (Requirements 1.4, 1.5).
        sa.Column("province_id", sa.Text(), nullable=True),
        sa.Column("municipality_id", sa.Text(), nullable=True),
        sa.Column("settlement_area_id", sa.Text(), nullable=True),
        sa.Column("is_unlocated", sa.Boolean(), nullable=False, server_default=sa.false()),
        # Routing (Requirement 6.2): owning Authority and the matched Road_Segment.
        sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=True),
        sa.Column(
            "road_segment_id", sa.Text(), sa.ForeignKey("road_segment.id", ondelete="RESTRICT"), nullable=True
        ),
        _created_at(),
        _updated_at(),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(_in("status", IncidentStatus), name="status"),
        sa.CheckConstraint(_in("severity", Severity), name="severity"),
        sa.CheckConstraint(
            _in("rejection_reason", _ordered(INCIDENT_REJECTION_REASONS, RejectionReason)),
            name="rejection_reason",
        ),
        # A rejected Incident always carries its reason, and only a rejected one does (5.5, 5.7).
        sa.CheckConstraint(
            f"(status = {_literal(IncidentStatus.REJECTED.value)}) = (rejection_reason IS NOT NULL)",
            name="rejection_reason_presence",
        ),
        sa.CheckConstraint(
            "(province_id IS NULL) = (municipality_id IS NULL)"
            " AND (municipality_id IS NULL) = (settlement_area_id IS NULL)",
            name="assignment_complete",
        ),
        sa.CheckConstraint("NOT is_unlocated OR settlement_area_id IS NULL", name="unlocated_unassigned"),
        # The Settlement_Area belongs to the Municipality, which belongs to the Province.
        sa.ForeignKeyConstraint(
            ["settlement_area_id", "municipality_id"],
            ["geographic_unit.id", "geographic_unit.parent_id"],
            name=op.f("fk_incident_settlement_area_in_municipality"),
        ),
        sa.ForeignKeyConstraint(
            ["municipality_id", "province_id"],
            ["geographic_unit.id", "geographic_unit.parent_id"],
            name=op.f("fk_incident_municipality_in_province"),
        ),
    )
    op.create_index(op.f("ix_incident_authority_id_status"), "incident", ["authority_id", "status"])
    op.create_index(op.f("ix_incident_settlement_area_id"), "incident", ["settlement_area_id"])
    op.create_index(op.f("ix_incident_road_segment_id"), "incident", ["road_segment_id"])
    op.create_index(
        op.f("ix_incident_unlocated"),
        "incident",
        ["created_at"],
        postgresql_where=sa.text("is_unlocated"),
    )
    _gist("ix_incident_location", "incident", "location")
    # Dedup finds the nearest open Incident within the merge distance in metres (5.1).
    _gist("ix_incident_open_location_geography", "incident", "(location::geography)", _in("status", open_statuses))


def _create_report() -> None:
    op.create_table(
        "report",
        _uuid_pk(),
        sa.Column("reference_number", sa.Text(), nullable=False, unique=True),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("location", wgs84_geometry("POINT"), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "reporter_user_id",
            sa.Uuid(),
            sa.ForeignKey("app_user.id", ondelete="SET NULL"),
            nullable=True,
            comment="Registered reporter; NULL for anonymous Reports (Requirement 4.6)",
        ),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(_length("reference_number", 1, 64), name="reference_number_length"),
        sa.CheckConstraint(_in("channel", ReportChannel), name="channel"),
        sa.CheckConstraint("char_length(description) <= 500", name="description_length"),
    )
    op.create_index(op.f("ix_report_incident_id"), "report", ["incident_id"])
    op.create_index(op.f("ix_report_reporter_user_id"), "report", ["reporter_user_id"])
    _gist("ix_report_location", "report", "location")


# --- Audit_Log (Requirement 16) ------------------------------------------------------------


def _create_audit_log() -> None:
    """Hash-chained Audit_Log entries (Requirements 16.1, 16.2).

    ``id`` orders the chain. ``entry_hash = SHA-256(prev_hash || canonical(entry))``; the
    first entry chains to a genesis ``prev_hash``. Unique ``prev_hash`` rejects a fork, so two
    writers cannot both append after the same entry. ``occurred_at`` is stored to the second.
    """
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("occurred_at", postgresql.TIMESTAMP(timezone=True, precision=0), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False, comment="User account id or Platform component name"),
        sa.Column("action_type", sa.Text(), nullable=False),
        sa.Column("record_type", sa.Text(), nullable=False),
        sa.Column("record_id", sa.Text(), nullable=False),
        sa.Column("previous_value", postgresql.JSONB(), nullable=True, comment="Empty for a create"),
        sa.Column("new_value", postgresql.JSONB(), nullable=True, comment="Empty for a delete"),
        sa.Column("prev_hash", postgresql.BYTEA(), nullable=False),
        sa.Column("entry_hash", postgresql.BYTEA(), nullable=False),
        sa.CheckConstraint(_length("actor", 1, 255), name="actor_length"),
        sa.CheckConstraint(_length("action_type", 1, 50), name="action_type_length"),
        sa.CheckConstraint(_length("record_type", 1, 100), name="record_type_length"),
        sa.CheckConstraint(_length("record_id", 1, 255), name="record_id_length"),
        sa.CheckConstraint(f"octet_length(prev_hash) = {SHA256_BYTES}", name="prev_hash_sha256"),
        sa.CheckConstraint(f"octet_length(entry_hash) = {SHA256_BYTES}", name="entry_hash_sha256"),
        sa.UniqueConstraint("prev_hash", name=op.f("uq_audit_log_prev_hash")),
        sa.UniqueConstraint("entry_hash", name=op.f("uq_audit_log_entry_hash")),
    )
    op.create_index(op.f("ix_audit_log_record"), "audit_log", ["record_type", "record_id", "id"])
    op.create_index(op.f("ix_audit_log_occurred_at"), "audit_log", ["occurred_at"])
