"""Dashboard aggregation: Campaign read tables maintained by the dashboard aggregation worker.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-24

Design "Roll-up aggregation model" and Requirements 1.6, 3.9, 3.14, 8.6. The tables are derived
data (CQRS read side): ``roadfix_dashboard_aggregation`` writes them from the operational tables
and every one can be rebuilt from those tables. They carry a ``dashboard_`` prefix and may be
served from a read replica. Foreign keys cascade, so derived rows never block an operational
delete. This revision adds:

* ``dashboard_incident_fact``: one row per Campaign and Campaign Incident with what the
  non-additive metrics need (status, Severity, Geographic_Units, Authority, first detection
  source, reported, verified and repaired times, SLA_Breach mark, Spend in the Campaign period).
  ``PARTITION BY HASH (campaign_id)`` into 8 partitions, so a Campaign's facts are read from one
  partition. A row with no Settlement_Area is an "unlocated" Incident (1.5): it is held for the
  separate unlocated count only and never enters the Geographic_Hierarchy roll-up (1.6, 3.9).
* ``dashboard_aggregate``: additive Campaign_Metrics (``roadfix_common.domain.DashboardMetric``)
  keyed by (Campaign, Settlement_Area, metric). Leaf values only: the composite foreign key on
  (``settlement_area_id``, ``settlement_area_level``) makes the database refuse any unit that is
  not a Settlement_Area, so a parent's value is always a sum over its Settlement_Areas through
  ``geographic_closure`` and the roll-up invariant holds by construction (3.9).
* ``dashboard_unlocated_aggregate``: the same additive metrics of the Campaign's unlocated
  Incidents, held outside the provincial tree and shown only at the national node.
* ``dashboard_filtered_aggregate``: additive counts and Spend keyed by (Campaign,
  Settlement_Area, Severity, status, first detection source, reported SAST day) for filtered
  drill-downs (3.12). Severity NULL is "not graded"; the key treats NULLs as equal.
* ``dashboard_budget_fact``: the Budget_Allocation split amounts recorded against units in a
  Campaign's scope for financial years overlapping the Campaign period, at the unit they were
  recorded against. Amounts recorded against a Settlement_Area are the leaf
  ``budget allocation`` metric; amounts recorded higher up stay here.
* ``dashboard_campaign_state``: per Campaign, the Campaign status the read tables were built
  for, when they were built, and ``refreshed_at``: the time up to which every committed change is
  included, shown as the "last updated" time (3.14).
* ``dashboard_pending_incident``: Incidents whose facts may be stale, written by the
  ``dashboard_pending_*`` triggers on ``incident`` (status, Severity, geography, Authority,
  verification and SLA_Breach columns) and ``spend_line``, in the writer's transaction, so every
  writer is covered whether or not its event reaches the worker. ``change_seq`` orders the queue
  and lets the worker remove only the entries it has processed.
* ``dashboard_reconciliation_alert``: mismatches between the read tables and what they are
  derived from, found by the reconciliation job, with a delivery outbox.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.domain.enums import (
    CampaignInclusion,
    CampaignStatus,
    DashboardMetric,
    FirstDetectionSource,
    GeographicLevel,
    IncidentStatus,
    Severity,
)
from sqlalchemy.dialects import postgresql

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FACT_PARTITIONS = 8
BUILT_STATUSES = (CampaignStatus.ACTIVE, CampaignStatus.CLOSED)
UNLOCATED_METRICS = tuple(m for m in DashboardMetric if m is not DashboardMetric.BUDGET_ALLOCATION)
FACT_TRACKED_COLUMNS = (
    "status",
    "severity",
    "province_id",
    "municipality_id",
    "settlement_area_id",
    "is_unlocated",
    "authority_id",
    "created_at",
    "verified_at",
    "sla_breach_marked_at",
    "sla_breach_repair_due_at",
)


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def _timestamp(name: str, *, nullable: bool = False, comment: str | None = None) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, comment=comment)


def _campaign() -> sa.Column:
    return sa.Column("campaign_id", sa.Uuid(), sa.ForeignKey("campaign.id", ondelete="CASCADE"), nullable=False)


def _unit(name: str, *, nullable: bool = True, comment: str | None = None) -> sa.Column:
    return sa.Column(
        name, sa.Text(), sa.ForeignKey("geographic_unit.id", ondelete="CASCADE"), nullable=nullable, comment=comment
    )


def _amount(name: str, comment: str | None = None) -> sa.Column:
    return sa.Column(name, sa.Numeric(18, 2), nullable=False, server_default=sa.text("0"), comment=comment)


def _count(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text("0"))


def _leaf_columns(table: str) -> list[sa.SchemaItem]:
    """``settlement_area_id`` restricted to Settlement_Area nodes by a composite foreign key."""
    level = _literal(GeographicLevel.SETTLEMENT_AREA.value)
    return [
        sa.Column("settlement_area_id", sa.Text(), nullable=False),
        sa.Column("settlement_area_level", sa.Text(), nullable=False, server_default=sa.text(level)),
        sa.CheckConstraint(f"settlement_area_level = {level}", name="settlement_area_level"),
        sa.ForeignKeyConstraint(
            ["settlement_area_id", "settlement_area_level"],
            ["geographic_unit.id", "geographic_unit.level"],
            name=op.f(f"fk_{table}_settlement_area"),
            ondelete="CASCADE",
        ),
    ]


def _create_state() -> None:
    op.create_table(
        "dashboard_campaign_state",
        sa.Column("campaign_id", sa.Uuid(), sa.ForeignKey("campaign.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("campaign_status", sa.Text(), nullable=False, comment="Campaign status the tables were built for"),
        _timestamp("built_at"),
        _timestamp("refreshed_at", comment="Every change committed before this time is included (3.14)"),
        _timestamp("reconciled_at", nullable=True),
        sa.CheckConstraint(_in("campaign_status", BUILT_STATUSES), name="campaign_status"),
        sa.CheckConstraint("refreshed_at >= built_at", name="refreshed_after_built"),
    )


def _create_fact() -> None:
    op.create_table(
        "dashboard_incident_fact",
        _campaign(),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="CASCADE"), nullable=False),
        sa.Column("inclusion", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=True),
        _unit("province_id"),
        _unit("municipality_id"),
        _unit("settlement_area_id", comment="NULL: unlocated, outside the provincial tree (1.6)"),
        sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="CASCADE"), nullable=True),
        sa.Column("source_type", sa.Text(), nullable=False, comment="First detection source (27.3)"),
        _timestamp("reported_at", comment="Incident created_at"),
        sa.Column("reported_on", sa.Date(), nullable=False, comment="SAST date of reported_at"),
        _timestamp("verified_at", nullable=True),
        _timestamp("repaired_at", nullable=True, comment="Latest change to repaired in the Campaign period"),
        _timestamp("sla_breach_marked_at", nullable=True),
        _timestamp("sla_breach_repair_due_at", nullable=True),
        sa.Column("repaired_within_sla", sa.Boolean(), nullable=False),
        _amount("spend", "Rand from Work_Orders closed in the Campaign period"),
        _timestamp("refreshed_at"),
        sa.PrimaryKeyConstraint("campaign_id", "incident_id", name=op.f("pk_dashboard_incident_fact")),
        sa.CheckConstraint(_in("inclusion", CampaignInclusion), name="inclusion"),
        sa.CheckConstraint(_in("status", IncidentStatus), name="status"),
        sa.CheckConstraint(_in("severity", Severity), name="severity"),
        sa.CheckConstraint(_in("source_type", FirstDetectionSource), name="source_type"),
        sa.CheckConstraint(
            "(province_id IS NULL) = (municipality_id IS NULL)"
            " AND (municipality_id IS NULL) = (settlement_area_id IS NULL)",
            name="assignment_complete",
        ),
        sa.CheckConstraint("spend >= 0", name="spend_non_negative"),
        postgresql_partition_by="HASH (campaign_id)",
    )
    for remainder in range(FACT_PARTITIONS):
        op.execute(
            f"CREATE TABLE dashboard_incident_fact_p{remainder} PARTITION OF dashboard_incident_fact"
            f" FOR VALUES WITH (MODULUS {FACT_PARTITIONS}, REMAINDER {remainder})"
        )
    op.create_index(
        op.f("ix_dashboard_incident_fact_campaign_id_settlement_area_id"),
        "dashboard_incident_fact",
        ["campaign_id", "settlement_area_id"],
    )
    op.create_index(op.f("ix_dashboard_incident_fact_incident_id"), "dashboard_incident_fact", ["incident_id"])
    op.create_index(
        op.f("ix_dashboard_incident_fact_sla_breach"),
        "dashboard_incident_fact",
        ["campaign_id", "sla_breach_marked_at"],
        postgresql_where=sa.text("sla_breach_marked_at IS NOT NULL"),
    )


def _create_aggregates() -> None:
    metrics = _in("metric", DashboardMetric)
    op.create_table(
        "dashboard_aggregate",
        _campaign(),
        *_leaf_columns("dashboard_aggregate"),
        sa.Column("metric", sa.Text(), nullable=False),
        _amount("value"),
        _timestamp("updated_at"),
        sa.PrimaryKeyConstraint("campaign_id", "settlement_area_id", "metric", name=op.f("pk_dashboard_aggregate")),
        sa.CheckConstraint(metrics, name="metric"),
        sa.CheckConstraint("value >= 0", name="value_non_negative"),
    )
    op.create_table(
        "dashboard_unlocated_aggregate",
        _campaign(),
        sa.Column("metric", sa.Text(), nullable=False),
        _amount("value"),
        _timestamp("updated_at"),
        sa.PrimaryKeyConstraint("campaign_id", "metric", name=op.f("pk_dashboard_unlocated_aggregate")),
        sa.CheckConstraint(_in("metric", UNLOCATED_METRICS), name="metric"),
        sa.CheckConstraint("value >= 0", name="value_non_negative"),
    )
    op.create_table(
        "dashboard_filtered_aggregate",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        _campaign(),
        *_leaf_columns("dashboard_filtered_aggregate"),
        sa.Column("severity", sa.Text(), nullable=True, comment="NULL: not graded"),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("source_type", sa.Text(), nullable=False),
        sa.Column("reported_on", sa.Date(), nullable=False, comment="SAST date the Incidents were reported"),
        _count("incidents"),
        _count("verified"),
        _count("repaired"),
        _count("repaired_within_sla"),
        _count("sla_divisor"),
        _count("sla_breach"),
        _amount("spend"),
        _timestamp("updated_at"),
        sa.UniqueConstraint(
            "campaign_id",
            "settlement_area_id",
            "severity",
            "status",
            "source_type",
            "reported_on",
            name=op.f("uq_dashboard_filtered_aggregate_key"),
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint(_in("severity", Severity), name="severity"),
        sa.CheckConstraint(_in("status", IncidentStatus), name="status"),
        sa.CheckConstraint(_in("source_type", FirstDetectionSource), name="source_type"),
        sa.CheckConstraint("incidents > 0", name="incidents_positive"),
    )
    op.create_table(
        "dashboard_budget_fact",
        _campaign(),
        sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="CASCADE"), nullable=False),
        sa.Column("financial_year", sa.SmallInteger(), nullable=False),
        _unit("geographic_unit_id", nullable=False, comment="Unit the split amount was recorded against"),
        sa.Column("is_settlement_area", sa.Boolean(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        _timestamp("refreshed_at"),
        sa.PrimaryKeyConstraint(
            "campaign_id", "authority_id", "financial_year", "geographic_unit_id", name=op.f("pk_dashboard_budget_fact")
        ),
        sa.CheckConstraint("amount > 0", name="amount_positive"),
    )
    op.create_index(
        op.f("ix_dashboard_budget_fact_campaign_id_geographic_unit_id"),
        "dashboard_budget_fact",
        ["campaign_id", "geographic_unit_id"],
    )


# --- Pending queue and its triggers ---------------------------------------------------------

_MARK = """
    INSERT INTO dashboard_pending_incident (incident_id, change_seq, marked_at)
    VALUES ({target}, nextval('dashboard_pending_incident_seq'), now())
    ON CONFLICT (incident_id) DO UPDATE SET change_seq = EXCLUDED.change_seq, marked_at = EXCLUDED.marked_at;"""

_INCIDENT_FUNCTION = f"""
CREATE FUNCTION dashboard_pending_incident_mark() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN{_MARK.format(target="NEW.id")}
    RETURN NULL;
END
$$
"""

_SPEND_FUNCTION = f"""
CREATE FUNCTION dashboard_pending_spend_mark() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN{_MARK.format(target="OLD.incident_id")}
    END IF;
    IF TG_OP <> 'DELETE' THEN{_MARK.format(target="NEW.incident_id")}
    END IF;
    RETURN NULL;
END
$$
"""


def _create_pending() -> None:
    op.execute("CREATE SEQUENCE dashboard_pending_incident_seq AS bigint")
    op.create_table(
        "dashboard_pending_incident",
        sa.Column("incident_id", sa.Uuid(), primary_key=True, comment="No foreign key: never blocks a writer"),
        sa.Column("change_seq", sa.BigInteger(), nullable=False),
        _timestamp("marked_at"),
    )
    op.create_index(op.f("ix_dashboard_pending_incident_change_seq"), "dashboard_pending_incident", ["change_seq"])
    op.execute(_INCIDENT_FUNCTION)
    op.execute(_SPEND_FUNCTION)
    old = ", ".join(f"OLD.{c}" for c in FACT_TRACKED_COLUMNS)
    new = ", ".join(f"NEW.{c}" for c in FACT_TRACKED_COLUMNS)
    op.execute(
        "CREATE TRIGGER dashboard_pending_incident_insert AFTER INSERT ON incident"
        " FOR EACH ROW EXECUTE FUNCTION dashboard_pending_incident_mark()"
    )
    op.execute(
        f"CREATE TRIGGER dashboard_pending_incident_update AFTER UPDATE OF {', '.join(FACT_TRACKED_COLUMNS)}"
        f" ON incident FOR EACH ROW WHEN (ROW({old}) IS DISTINCT FROM ROW({new}))"
        " EXECUTE FUNCTION dashboard_pending_incident_mark()"
    )
    op.execute(
        "CREATE TRIGGER dashboard_pending_spend AFTER INSERT OR UPDATE OR DELETE ON spend_line"
        " FOR EACH ROW EXECUTE FUNCTION dashboard_pending_spend_mark()"
    )


def _create_alerts() -> None:
    op.create_table(
        "dashboard_reconciliation_alert",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        _campaign(),
        _timestamp("raised_at"),
        sa.Column("mismatch_count", sa.Integer(), nullable=False),
        sa.Column("mismatches", postgresql.JSONB(), nullable=False, comment="Mismatches by kind, with samples"),
        sa.Column("repaired", sa.Boolean(), nullable=False, comment="The read tables were rebuilt afterwards"),
        _timestamp("delivered_at", nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint("mismatch_count > 0", name="mismatch_count_positive"),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        sa.CheckConstraint("delivered_at IS NULL OR delivered_at >= raised_at", name="delivered_after_raised"),
    )
    op.create_index(
        op.f("ix_dashboard_reconciliation_alert_undelivered"),
        "dashboard_reconciliation_alert",
        ["raised_at"],
        postgresql_where=sa.text("delivered_at IS NULL"),
    )


def upgrade() -> None:
    _create_state()
    _create_fact()
    _create_aggregates()
    _create_pending()
    _create_alerts()


def downgrade() -> None:
    op.drop_table("dashboard_reconciliation_alert")
    op.execute("DROP TRIGGER IF EXISTS dashboard_pending_spend ON spend_line")
    op.execute("DROP TRIGGER IF EXISTS dashboard_pending_incident_update ON incident")
    op.execute("DROP TRIGGER IF EXISTS dashboard_pending_incident_insert ON incident")
    op.execute("DROP FUNCTION IF EXISTS dashboard_pending_spend_mark()")
    op.execute("DROP FUNCTION IF EXISTS dashboard_pending_incident_mark()")
    op.drop_table("dashboard_pending_incident")
    op.execute("DROP SEQUENCE IF EXISTS dashboard_pending_incident_seq")
    op.drop_table("dashboard_budget_fact")
    op.drop_table("dashboard_filtered_aggregate")
    op.drop_table("dashboard_unlocated_aggregate")
    op.drop_table("dashboard_aggregate")
    # Dropping the partitioned table drops its partitions.
    op.drop_table("dashboard_incident_fact")
    op.drop_table("dashboard_campaign_state")
