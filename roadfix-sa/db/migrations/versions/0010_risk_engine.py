"""Risk_Engine: the Risk_Score on each Incident, damage/accident Reports, proximity data and
the triggers that mark a Risk_Score out of date.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-17

Requirements 9.1-9.4 and 9.7. This revision adds:

* ``incident.risk_score`` (integer 0-100), ``incident.risk_missing_factors`` (the factors whose
  input was unavailable and contributed 0), the generated ``incident.risk_partial`` (any factor
  missing), ``incident.risk_factors`` (the inputs, weights and proximity distance the score was
  calculated from) and ``incident.risk_calculated_at``. All five are set together.
* ``incident.risk_stale_since``: set when an input or weight of a scored Incident (status
  verified, assigned or scheduled) changes; the Risk_Engine recalculates and clears it. It is
  set by the triggers below, in the transaction of the change, so no writer can change an input
  without the Risk_Engine's sweep seeing it.
* ``report.damage_or_accident``: the Report records vehicle damage or an accident. The
  ``damage_reports`` factor counts the linked Reports with this flag.
* ``proximity_dataset`` and ``proximity_feature``: schools, clinics and freight routes. A
  dataset is one loaded source of one kind with the area it covers (``coverage``); its
  features are points, areas or lines. A proximity factor is present when a feature of its
  kind lies within the proximity distance of the Incident, absent when none does and the
  Incident lies inside a dataset's coverage of that kind, and unavailable (missing) otherwise.

Traffic volume, road class and speed limit are read from the matched Road_Segment's
``properties`` (``traffic_volume_aadt``, ``road_class``, ``speed_limit_kmh``), which the
GeoJSON import keeps (7.7).

Triggers setting ``risk_stale_since`` (``coalesce``, so the earliest unprocessed change is kept):

* ``incident_risk_inputs`` (BEFORE INSERT/UPDATE on ``incident``): status, Severity, Authority,
  matched Road_Segment or location changed while the status is scored.
* ``report_risk_inputs``: a damage/accident Report is linked, re-linked, unlinked, deleted, or
  its flag changes.
* ``road_segment_risk_inputs``: a Road_Segment's ``properties`` change; marks its Incidents.
* ``proximity_feature_risk_inputs`` and ``proximity_dataset_risk_inputs``: a feature or a
  coverage area is added, changed or removed; marks Incidents within the largest allowed
  proximity distance (5,000 m) of the feature, or inside the coverage.
* ``authority_config_risk_inputs``: an Authority's Risk_Score weights or proximity distance
  change; marks the Authority's Incidents.

Existing scored Incidents are marked so the first sweep scores them.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.config import RANGE_FIELDS, RiskFactor
from roadfix_common.db import wgs84_geometry
from roadfix_common.domain.enums import (
    RISK_SCORED_STATUSES,
    IncidentStatus,
    ProximityFeatureKind,
)
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Iterable[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def _length(column: str, low: int, high: int) -> str:
    return f"char_length({column}) BETWEEN {low} AND {high}"


SCORED = _in("{row}.status", [s.value for s in IncidentStatus if s in RISK_SCORED_STATUSES])
"""``{row}.status IN ('verified', 'assigned', 'scheduled')``; format ``row`` as NEW, OLD or i."""

MAX_PROXIMITY_M = RANGE_FIELDS["proximity_distance_m"].maximum

OPTIONAL_FACTORS = [
    f.value for f in RiskFactor if f not in (RiskFactor.SEVERITY, RiskFactor.DAMAGE_REPORTS)
]
"""Factors whose input can be unavailable (9.7); Severity and the damage count always exist."""

_MARK = "risk_stale_since = coalesce(risk_stale_since, now())"

_FUNCTIONS: dict[str, str] = {
    "incident_risk_inputs": f"""
CREATE FUNCTION incident_risk_inputs() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF {SCORED.format(row="NEW")} AND (
        TG_OP = 'INSERT'
        OR ROW(OLD.status, OLD.severity, OLD.authority_id, OLD.road_segment_id)
           IS DISTINCT FROM ROW(NEW.status, NEW.severity, NEW.authority_id, NEW.road_segment_id)
        OR NOT ST_Equals(OLD.location, NEW.location)
    ) THEN
        NEW.risk_stale_since := coalesce(NEW.risk_stale_since, now());
    END IF;
    RETURN NEW;
END
$$
""",
    "report_risk_inputs": f"""
CREATE FUNCTION report_risk_inputs() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') AND OLD.damage_or_accident AND OLD.incident_id IS NOT NULL THEN
        UPDATE incident i SET {_MARK} WHERE i.id = OLD.incident_id AND {SCORED.format(row="i")};
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') AND NEW.damage_or_accident AND NEW.incident_id IS NOT NULL THEN
        UPDATE incident i SET {_MARK} WHERE i.id = NEW.incident_id AND {SCORED.format(row="i")};
    END IF;
    RETURN NULL;
END
$$
""",
    "road_segment_risk_inputs": f"""
CREATE FUNCTION road_segment_risk_inputs() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE incident i SET {_MARK} WHERE i.road_segment_id = NEW.id AND {SCORED.format(row="i")};
    RETURN NULL;
END
$$
""",
    "proximity_feature_risk_inputs": f"""
CREATE FUNCTION proximity_feature_risk_inputs() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        UPDATE incident i SET {_MARK}
        WHERE {SCORED.format(row="i")}
          AND ST_DWithin(i.location::geography, OLD.geometry::geography, {MAX_PROXIMITY_M});
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        UPDATE incident i SET {_MARK}
        WHERE {SCORED.format(row="i")}
          AND ST_DWithin(i.location::geography, NEW.geometry::geography, {MAX_PROXIMITY_M});
    END IF;
    RETURN NULL;
END
$$
""",
    "proximity_dataset_risk_inputs": f"""
CREATE FUNCTION proximity_dataset_risk_inputs() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        UPDATE incident i SET {_MARK} WHERE {SCORED.format(row="i")} AND ST_Covers(OLD.coverage, i.location);
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        UPDATE incident i SET {_MARK} WHERE {SCORED.format(row="i")} AND ST_Covers(NEW.coverage, i.location);
    END IF;
    RETURN NULL;
END
$$
""",
    "authority_config_risk_inputs": f"""
CREATE FUNCTION authority_config_risk_inputs() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT'
       OR ROW(OLD.risk_weights, OLD.proximity_distance_m) IS DISTINCT FROM ROW(NEW.risk_weights, NEW.proximity_distance_m)
    THEN
        UPDATE incident i SET {_MARK} WHERE i.authority_id = NEW.authority_id AND {SCORED.format(row="i")};
    END IF;
    RETURN NULL;
END
$$
""",
}

_TRIGGERS: dict[str, str] = {
    "incident_risk_inputs": (
        "CREATE TRIGGER incident_risk_inputs BEFORE INSERT OR UPDATE OF status, severity, authority_id,"
        " road_segment_id, location ON incident FOR EACH ROW EXECUTE FUNCTION incident_risk_inputs()"
    ),
    "report_risk_inputs": (
        "CREATE TRIGGER report_risk_inputs AFTER INSERT OR UPDATE OF incident_id, damage_or_accident OR DELETE"
        " ON report FOR EACH ROW EXECUTE FUNCTION report_risk_inputs()"
    ),
    "road_segment_risk_inputs": (
        "CREATE TRIGGER road_segment_risk_inputs AFTER UPDATE OF properties ON road_segment FOR EACH ROW"
        " WHEN (OLD.properties IS DISTINCT FROM NEW.properties) EXECUTE FUNCTION road_segment_risk_inputs()"
    ),
    "proximity_feature_risk_inputs": (
        "CREATE TRIGGER proximity_feature_risk_inputs AFTER INSERT OR UPDATE OF geometry, kind OR DELETE"
        " ON proximity_feature FOR EACH ROW EXECUTE FUNCTION proximity_feature_risk_inputs()"
    ),
    "proximity_dataset_risk_inputs": (
        "CREATE TRIGGER proximity_dataset_risk_inputs AFTER INSERT OR UPDATE OF coverage, kind OR DELETE"
        " ON proximity_dataset FOR EACH ROW EXECUTE FUNCTION proximity_dataset_risk_inputs()"
    ),
    "authority_config_risk_inputs": (
        "CREATE TRIGGER authority_config_risk_inputs AFTER INSERT OR UPDATE ON authority_config"
        " FOR EACH ROW EXECUTE FUNCTION authority_config_risk_inputs()"
    ),
}

_TRIGGER_TABLES = {
    "incident_risk_inputs": "incident",
    "report_risk_inputs": "report",
    "road_segment_risk_inputs": "road_segment",
    "proximity_feature_risk_inputs": "proximity_feature",
    "proximity_dataset_risk_inputs": "proximity_dataset",
    "authority_config_risk_inputs": "authority_config",
}


def _add_incident_columns() -> None:
    op.add_column("incident", sa.Column("risk_score", sa.SmallInteger(), nullable=True, comment="Risk_Score 0-100 (9.1)"))
    op.add_column(
        "incident",
        sa.Column(
            "risk_missing_factors",
            postgresql.ARRAY(sa.Text()),
            nullable=True,
            comment="Factors whose input was unavailable and contributed 0 (9.7)",
        ),
    )
    op.add_column(
        "incident",
        sa.Column(
            "risk_partial",
            sa.Boolean(),
            sa.Computed("cardinality(risk_missing_factors) > 0", persisted=True),
            comment='The Risk_Score is "partial" (9.7)',
        ),
    )
    op.add_column(
        "incident",
        sa.Column("risk_factors", postgresql.JSONB(), nullable=True, comment="Inputs and weights of the Risk_Score"),
    )
    op.add_column("incident", sa.Column("risk_calculated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "incident",
        sa.Column(
            "risk_stale_since",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="An input or weight changed since the Risk_Score was calculated (9.4)",
        ),
    )
    op.create_check_constraint(op.f("ck_incident_risk_score_range"), "incident", "risk_score BETWEEN 0 AND 100")
    op.create_check_constraint(
        op.f("ck_incident_risk_complete"),
        "incident",
        "(risk_score IS NULL) = (risk_calculated_at IS NULL)"
        " AND (risk_score IS NULL) = (risk_missing_factors IS NULL)"
        " AND (risk_score IS NULL) = (risk_factors IS NULL)",
    )
    allowed = ", ".join(_literal(f) for f in OPTIONAL_FACTORS)
    op.create_check_constraint(
        op.f("ck_incident_risk_missing_factors"), "incident", f"risk_missing_factors <@ ARRAY[{allowed}]::text[]"
    )
    op.create_check_constraint(
        op.f("ck_incident_risk_factors_object"),
        "incident",
        "risk_factors IS NULL OR jsonb_typeof(risk_factors) = 'object'",
    )
    op.create_index(
        op.f("ix_incident_risk_stale"),
        "incident",
        ["risk_stale_since"],
        postgresql_where=sa.text("risk_stale_since IS NOT NULL"),
    )


def _create_proximity_tables() -> None:
    kinds = [k.value for k in ProximityFeatureKind]
    op.create_table(
        "proximity_dataset",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("coverage", wgs84_geometry("GEOMETRY"), nullable=False, comment="Area the dataset is complete for"),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(_length("id", 1, 100), name="id_length"),
        sa.CheckConstraint(_length("name", 1, 200), name="name_length"),
        sa.CheckConstraint(_in("kind", kinds), name="kind"),
        sa.CheckConstraint("GeometryType(coverage) IN ('POLYGON', 'MULTIPOLYGON')", name="coverage_areal"),
        sa.UniqueConstraint("id", "kind", name=op.f("uq_proximity_dataset_id_kind")),
    )
    op.execute("CREATE INDEX ix_proximity_dataset_coverage ON proximity_dataset USING gist (coverage)")
    op.create_table(
        "proximity_feature",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("dataset_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False, comment="The dataset's kind"),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("geometry", wgs84_geometry("GEOMETRY"), nullable=False),
        sa.Column("properties", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.ForeignKeyConstraint(
            ["dataset_id", "kind"],
            ["proximity_dataset.id", "proximity_dataset.kind"],
            name=op.f("fk_proximity_feature_dataset"),
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        sa.CheckConstraint("char_length(name) <= 200", name="name_length"),
        sa.CheckConstraint("jsonb_typeof(properties) = 'object'", name="properties_object"),
        sa.CheckConstraint(
            "GeometryType(geometry) IN ('POINT', 'MULTIPOINT', 'POLYGON', 'MULTIPOLYGON', 'LINESTRING', 'MULTILINESTRING')",
            name="geometry_type",
        ),
    )
    op.create_index(op.f("ix_proximity_feature_dataset_id"), "proximity_feature", ["dataset_id"])
    op.execute(
        "CREATE INDEX ix_proximity_feature_geography ON proximity_feature USING gist ((geometry::geography))"
    )


def upgrade() -> None:
    _add_incident_columns()
    op.add_column(
        "report",
        sa.Column(
            "damage_or_accident",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
            comment="The Report records vehicle damage or an accident (9.1)",
        ),
    )
    op.create_index(
        op.f("ix_report_damage_or_accident"),
        "report",
        ["incident_id"],
        postgresql_where=sa.text("damage_or_accident"),
    )
    _create_proximity_tables()
    for name, function in _FUNCTIONS.items():
        op.execute(function)
        op.execute(_TRIGGERS[name])
    op.execute(f"UPDATE incident i SET risk_stale_since = now() WHERE {SCORED.format(row='i')}")


def downgrade() -> None:
    for name, table in _TRIGGER_TABLES.items():
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
        op.execute(f"DROP FUNCTION IF EXISTS {name}()")
    op.drop_table("proximity_feature")
    op.drop_table("proximity_dataset")
    op.drop_index(op.f("ix_report_damage_or_accident"), table_name="report")
    op.drop_column("report", "damage_or_accident")
    op.drop_index(op.f("ix_incident_risk_stale"), table_name="incident")
    for name in ("risk_factors_object", "risk_missing_factors", "risk_complete", "risk_score_range"):
        op.drop_constraint(op.f(f"ck_incident_{name}"), "incident", type_="check")
    for column in (
        "risk_stale_since",
        "risk_calculated_at",
        "risk_factors",
        "risk_partial",
        "risk_missing_factors",
        "risk_score",
    ):
        op.drop_column("incident", column)
