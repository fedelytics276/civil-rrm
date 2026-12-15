"""Incident geographic assignment bookkeeping and the War_Room triage queue.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13

Requirements 1.4, 1.5, 1.7 and 1.8. The baseline ``incident`` table already holds the
assignment (``province_id``, ``municipality_id``, ``settlement_area_id``) and the
``is_unlocated`` flag. This revision adds:

* ``incident.geo_boundary_version``: the boundary version the assignment was decided against.
  The boundary version is the id of the latest ``geographic_unit`` Audit_Log entry (every
  added, changed or removed Geographic_Unit of a boundary load writes one, in the load's
  transaction), or 0 before any load. NULL means the assignment job has not run yet, so the
  Incident is pending its first assignment. An open Incident whose version is below the
  current one is re-assigned after a boundary load.
* ``incident.geo_assigned_at``: when that decision was made.
* ``triage_queue_item``: the War_Room triage queue (glossary). One open item per Incident and
  reason; resolving an item records who resolved it and when. Reasons come from
  ``roadfix_common.domain.TriageReason``.
* an ``audit_log (record_type, id)`` index so the current boundary version is one index probe.

Existing Incidents get NULL (pending), so the assignment job evaluates them on its next sweep.
Incidents already flagged unlocated are placed in the triage queue.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from roadfix_common.domain.enums import OPEN_INCIDENT_STATUSES, IncidentStatus, TriageReason

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


_OPEN_STATUSES = [s.value for s in IncidentStatus if s in OPEN_INCIDENT_STATUSES]


def upgrade() -> None:
    op.add_column(
        "incident",
        sa.Column(
            "geo_boundary_version",
            sa.BigInteger(),
            nullable=True,
            comment="Boundary version of the last geographic assignment; NULL while pending (Requirement 1.4)",
        ),
    )
    op.add_column("incident", sa.Column("geo_assigned_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_incident_geo_assignment_recorded"),
        "incident",
        "(geo_boundary_version IS NULL) = (geo_assigned_at IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_incident_geo_boundary_version_non_negative"), "incident", "geo_boundary_version >= 0"
    )
    op.create_index(
        op.f("ix_incident_geo_pending"),
        "incident",
        ["created_at"],
        postgresql_where=sa.text("geo_boundary_version IS NULL"),
    )
    op.create_index(
        op.f("ix_incident_open_geo_boundary_version"),
        "incident",
        ["geo_boundary_version"],
        postgresql_where=sa.text(_in("status", _OPEN_STATUSES)),
    )
    op.create_index(op.f("ix_audit_log_record_type_id"), "audit_log", ["record_type", "id"])

    op.create_table(
        "triage_queue_item",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("detail", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("reason", [r.value for r in TriageReason]), name="reason"),
        sa.CheckConstraint("jsonb_typeof(detail) = 'object'", name="detail_object"),
        sa.CheckConstraint("(resolved_at IS NULL) = (resolved_by IS NULL)", name="resolution_complete"),
        sa.CheckConstraint("resolved_at IS NULL OR resolved_at >= queued_at", name="resolved_after_queued"),
        sa.CheckConstraint("char_length(resolved_by) BETWEEN 1 AND 255", name="resolved_by_length"),
    )
    op.create_index(
        op.f("uq_triage_queue_item_open_incident_reason"),
        "triage_queue_item",
        ["incident_id", "reason"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_index(
        op.f("ix_triage_queue_item_open_reason_queued_at"),
        "triage_queue_item",
        ["reason", "queued_at"],
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.execute(
        "INSERT INTO triage_queue_item (incident_id, reason, queued_at)"
        f" SELECT id, {_literal(TriageReason.UNLOCATED.value)}, now() FROM incident WHERE is_unlocated"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_triage_queue_item_open_reason_queued_at"), table_name="triage_queue_item")
    op.drop_index(op.f("uq_triage_queue_item_open_incident_reason"), table_name="triage_queue_item")
    op.drop_table("triage_queue_item")
    op.drop_index(op.f("ix_audit_log_record_type_id"), table_name="audit_log")
    op.drop_index(op.f("ix_incident_open_geo_boundary_version"), table_name="incident")
    op.drop_index(op.f("ix_incident_geo_pending"), table_name="incident")
    op.drop_constraint(op.f("ck_incident_geo_boundary_version_non_negative"), "incident", type_="check")
    op.drop_constraint(op.f("ck_incident_geo_assignment_recorded"), "incident", type_="check")
    op.drop_column("incident", "geo_assigned_at")
    op.drop_column("incident", "geo_boundary_version")
