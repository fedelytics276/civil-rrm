"""Campaign_Manager: Campaigns, geographic scope, targets, participants and frozen Campaign Incidents.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-23

Requirements 2.1-2.10. This revision adds:

* ``incident_status_history``: the status and Severity of every Incident from each change on,
  written by the ``incident_status_history_*`` triggers on ``incident`` so that every writer is
  covered without code changes. A row's ``changed_at`` is the Incident ``created_at`` for an
  insert and ``updated_at`` for an update (every service sets ``updated_at`` from its SAST clock
  when it changes the status); an update that leaves ``updated_at`` unchanged uses the database
  time. The Campaign Incident rule needs the status an Incident had at 00:00:00 SAST on the
  Campaign start date (2.7), and the freeze at close needs the status and Severity as they
  stood at 23:59:59 SAST on the end date (2.8). Incidents that exist before this revision are
  back-filled as open since creation and, when closed or rejected, terminal since their last
  update.
* ``campaign``: name (1 to 100 characters), status (``roadfix_common.domain.CampaignStatus``),
  the start and end dates and the instants they stand for in SAST (``starts_at`` is 00:00:00 on
  the start date; ``ends_at`` is 00:00:00 on the day after the end date, exclusive), the
  geographic scope level (National, Province or Municipality, 2.2) and when the Campaign was
  activated, closed and its Campaign_Metrics frozen (23:59:59 SAST on the end date, 2.8).
* ``campaign_scope``: the Geographic_Units of the scope, all of the Campaign's scope level; the
  composite foreign keys make the database refuse a unit of another level (2.2).
* ``campaign_target``: targets per Geographic_Unit in scope (2.3): Incidents repaired (whole
  number 1 to 1,000,000), median repair time of one Severity (whole hours 1 to 8,760) and SLA
  compliance rate (0.0% to 100.0%); one target per unit, measure and Severity.
* ``campaign_participant``: Authorities whose Roads_Manager confirmed participation, with the
  confirmation date (2.6).
* ``campaign_notification``: the delivery outbox of the creation notice to the Roads_Managers
  of every Authority owning a Road_Segment in scope (2.5), one row per Authority.
* ``campaign_incident``: the Campaign Incidents of a closed Campaign, frozen at close with their
  status, Severity and Geographic_Units as they stood at the end of the end date (2.8). While a
  Campaign is active its Incidents are evaluated live by the rule in
  ``roadfix_campaigns.inclusion``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.domain.enums import (
    CampaignInclusion,
    CampaignStatus,
    CampaignTargetMeasure,
    GeographicLevel,
    IncidentStatus,
    Severity,
)

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_NAME_LENGTH = 100
MAX_REPAIRED_TARGET = 1_000_000
MAX_MEDIAN_HOURS = 8760
SCOPE_LEVELS = (GeographicLevel.NATIONAL, GeographicLevel.PROVINCE, GeographicLevel.MUNICIPALITY)
TERMINAL_STATUSES = (IncidentStatus.CLOSED, IncidentStatus.REJECTED)


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def _timestamp(name: str, *, nullable: bool = False, comment: str | None = None) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, comment=comment)


def _campaign(ondelete: str = "RESTRICT") -> sa.Column:
    return sa.Column("campaign_id", sa.Uuid(), sa.ForeignKey("campaign.id", ondelete=ondelete), nullable=False)


def _authority() -> sa.Column:
    return sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=False)


# --- Incident status history ----------------------------------------------------------------

_HISTORY_FUNCTION = """
CREATE FUNCTION incident_status_history_record() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO incident_status_history (incident_id, changed_at, status, severity)
    VALUES (
        NEW.id,
        CASE
            WHEN TG_OP = 'INSERT' THEN NEW.created_at
            WHEN NEW.updated_at > OLD.updated_at THEN NEW.updated_at
            ELSE GREATEST(now(), NEW.updated_at)
        END,
        NEW.status,
        NEW.severity
    );
    RETURN NULL;
END
$$
"""


def _create_status_history() -> None:
    op.create_table(
        "incident_status_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="CASCADE"), nullable=False),
        _timestamp("changed_at", comment="From the Incident created_at or updated_at"),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("status", IncidentStatus), name="status"),
        sa.CheckConstraint(_in("severity", Severity), name="severity"),
    )
    op.create_index(
        op.f("ix_incident_status_history_incident_id_changed_at"),
        "incident_status_history",
        ["incident_id", "changed_at"],
    )
    terminal = _in("status", TERMINAL_STATUSES)
    received = _literal(IncidentStatus.RECEIVED.value)
    op.execute(
        "INSERT INTO incident_status_history (incident_id, changed_at, status, severity)"
        f" SELECT id, created_at, CASE WHEN {terminal} AND updated_at > created_at THEN {received} ELSE status END,"
        " severity FROM incident"
    )
    op.execute(
        "INSERT INTO incident_status_history (incident_id, changed_at, status, severity)"
        f" SELECT id, updated_at, status, severity FROM incident WHERE {terminal} AND updated_at > created_at"
    )
    op.execute(_HISTORY_FUNCTION)
    op.execute(
        "CREATE TRIGGER incident_status_history_insert AFTER INSERT ON incident"
        " FOR EACH ROW EXECUTE FUNCTION incident_status_history_record()"
    )
    op.execute(
        "CREATE TRIGGER incident_status_history_update AFTER UPDATE OF status, severity ON incident"
        " FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status OR OLD.severity IS DISTINCT FROM NEW.severity)"
        " EXECUTE FUNCTION incident_status_history_record()"
    )


# --- Campaigns ------------------------------------------------------------------------------


def _create_campaign() -> None:
    scheduled = _literal(CampaignStatus.SCHEDULED.value)
    closed = _literal(CampaignStatus.CLOSED.value)
    op.create_table(
        "campaign",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("scope_level", sa.Text(), nullable=False, comment="National, Province or Municipality (2.2)"),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        _timestamp("starts_at", comment="00:00:00 SAST on the start date"),
        _timestamp("ends_at", comment="00:00:00 SAST on the day after the end date (exclusive)"),
        _timestamp("created_at"),
        sa.Column("created_by", sa.Text(), nullable=False, comment="War_Room_Operator account"),
        _timestamp("activated_at", nullable=True),
        _timestamp("closed_at", nullable=True),
        _timestamp("metrics_frozen_at", nullable=True, comment="23:59:59 SAST on the end date (2.8)"),
        sa.CheckConstraint(f"char_length(name) BETWEEN 1 AND {MAX_NAME_LENGTH}", name="name_length"),
        sa.CheckConstraint(_in("status", CampaignStatus), name="status"),
        sa.CheckConstraint(_in("scope_level", SCOPE_LEVELS), name="scope_level"),
        sa.CheckConstraint("end_date >= start_date", name="end_not_before_start"),
        sa.CheckConstraint("ends_at > starts_at", name="ends_after_start"),
        sa.CheckConstraint("char_length(created_by) BETWEEN 1 AND 255", name="created_by_length"),
        sa.CheckConstraint(f"(status = {scheduled}) = (activated_at IS NULL)", name="activated_presence"),
        sa.CheckConstraint(
            f"(status = {closed}) = (closed_at IS NOT NULL) AND (closed_at IS NULL) = (metrics_frozen_at IS NULL)",
            name="closed_presence",
        ),
        sa.UniqueConstraint("id", "scope_level", name=op.f("uq_campaign_id_scope_level")),
    )
    op.create_index(
        op.f("ix_campaign_not_closed"),
        "campaign",
        ["status", "starts_at"],
        postgresql_where=sa.text(f"status <> {closed}"),
    )
    op.create_table(
        "campaign_scope",
        sa.Column("campaign_id", sa.Uuid(), nullable=False),
        sa.Column("scope_level", sa.Text(), nullable=False),
        sa.Column("geographic_unit_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("campaign_id", "geographic_unit_id", name=op.f("pk_campaign_scope")),
        # Every scope unit has the Campaign's scope level (2.2).
        sa.ForeignKeyConstraint(
            ["campaign_id", "scope_level"],
            ["campaign.id", "campaign.scope_level"],
            name=op.f("fk_campaign_scope_campaign"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["geographic_unit_id", "scope_level"],
            ["geographic_unit.id", "geographic_unit.level"],
            name=op.f("fk_campaign_scope_geographic_unit"),
            ondelete="RESTRICT",
        ),
    )
    op.create_index(op.f("ix_campaign_scope_geographic_unit_id"), "campaign_scope", ["geographic_unit_id"])


def _create_targets() -> None:
    repaired = _literal(CampaignTargetMeasure.INCIDENTS_REPAIRED.value)
    median = _literal(CampaignTargetMeasure.MEDIAN_REPAIR_TIME.value)
    sla = _literal(CampaignTargetMeasure.SLA_COMPLIANCE_RATE.value)
    op.create_table(
        "campaign_target",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        _campaign("CASCADE"),
        sa.Column(
            "geographic_unit_id",
            sa.Text(),
            sa.ForeignKey("geographic_unit.id", ondelete="RESTRICT"),
            nullable=False,
            comment="A scope unit or a unit below one (2.3)",
        ),
        sa.Column("measure", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=True, comment="Only for the median repair time"),
        sa.Column("value", sa.Numeric(8, 1), nullable=False),
        sa.UniqueConstraint(
            "campaign_id",
            "geographic_unit_id",
            "measure",
            "severity",
            name=op.f("uq_campaign_target_campaign_id_unit_measure_severity"),
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint(_in("measure", CampaignTargetMeasure), name="measure"),
        sa.CheckConstraint(_in("severity", Severity), name="severity"),
        sa.CheckConstraint(f"(measure = {median}) = (severity IS NOT NULL)", name="severity_presence"),
        sa.CheckConstraint(
            f"(measure <> {repaired} OR (value BETWEEN 1 AND {MAX_REPAIRED_TARGET} AND value = trunc(value)))"
            f" AND (measure <> {median} OR (value BETWEEN 1 AND {MAX_MEDIAN_HOURS} AND value = trunc(value)))"
            f" AND (measure <> {sla} OR value BETWEEN 0 AND 100)",
            name="value_range",
        ),
    )


def _create_participation() -> None:
    op.create_table(
        "campaign_participant",
        _campaign(),
        _authority(),
        sa.Column("confirmed_on", sa.Date(), nullable=False, comment="SAST confirmation date (2.6)"),
        _timestamp("confirmed_at"),
        sa.Column("confirmed_by", sa.Text(), nullable=False, comment="Roads_Manager account"),
        sa.PrimaryKeyConstraint("campaign_id", "authority_id", name=op.f("pk_campaign_participant")),
        sa.CheckConstraint("char_length(confirmed_by) BETWEEN 1 AND 255", name="confirmed_by_length"),
    )
    op.create_index(op.f("ix_campaign_participant_authority_id"), "campaign_participant", ["authority_id"])
    op.create_table(
        "campaign_notification",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        _campaign(),
        _authority(),
        _timestamp("created_at"),
        _timestamp("delivered_at", nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.UniqueConstraint("campaign_id", "authority_id", name=op.f("uq_campaign_notification_campaign_id_authority_id")),
        sa.CheckConstraint("delivered_at IS NULL OR delivered_at >= created_at", name="delivered_after_created"),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
    )
    op.create_index(
        op.f("ix_campaign_notification_undelivered"),
        "campaign_notification",
        ["created_at"],
        postgresql_where=sa.text("delivered_at IS NULL"),
    )


def _create_campaign_incident() -> None:
    def unit(name: str) -> sa.Column:
        return sa.Column(name, sa.Text(), sa.ForeignKey("geographic_unit.id", ondelete="RESTRICT"), nullable=False)

    op.create_table(
        "campaign_incident",
        _campaign(),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("inclusion", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, comment="Status at 23:59:59 SAST on the end date"),
        sa.Column("severity", sa.Text(), nullable=True, comment="Severity at 23:59:59 SAST on the end date"),
        unit("province_id"),
        unit("municipality_id"),
        unit("settlement_area_id"),
        sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=True),
        _timestamp("reported_at", comment="Incident created_at"),
        _timestamp("frozen_at", comment="23:59:59 SAST on the end date"),
        sa.PrimaryKeyConstraint("campaign_id", "incident_id", name=op.f("pk_campaign_incident")),
        sa.CheckConstraint(_in("inclusion", CampaignInclusion), name="inclusion"),
        sa.CheckConstraint(_in("status", IncidentStatus), name="status"),
        sa.CheckConstraint(_in("severity", Severity), name="severity"),
    )
    op.create_index(
        op.f("ix_campaign_incident_campaign_id_settlement_area_id"),
        "campaign_incident",
        ["campaign_id", "settlement_area_id"],
    )
    op.create_index(op.f("ix_campaign_incident_incident_id"), "campaign_incident", ["incident_id"])


def upgrade() -> None:
    _create_status_history()
    _create_campaign()
    _create_targets()
    _create_participation()
    _create_campaign_incident()


def downgrade() -> None:
    op.drop_table("campaign_incident")
    op.drop_table("campaign_notification")
    op.drop_table("campaign_participant")
    op.drop_table("campaign_target")
    op.drop_table("campaign_scope")
    op.drop_table("campaign")
    op.execute("DROP TRIGGER IF EXISTS incident_status_history_update ON incident")
    op.execute("DROP TRIGGER IF EXISTS incident_status_history_insert ON incident")
    op.execute("DROP FUNCTION IF EXISTS incident_status_history_record()")
    op.drop_table("incident_status_history")
