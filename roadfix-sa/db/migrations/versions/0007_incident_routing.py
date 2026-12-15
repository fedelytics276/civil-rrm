"""Routing_Engine: routing bookkeeping on the Incident and the assignment history.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-14

Requirements 6.2-6.5, 6.11 and 18.7. The baseline ``incident`` table already holds the
assigned Authority (``authority_id``) and the matched Road_Segment (``road_segment_id``).
This revision adds:

* ``incident.routed_at``: when the Routing_Engine evaluated the verified Incident, whether it
  assigned it or placed it in the War_Room triage queue. A ``verified`` Incident with NULL
  ``routed_at`` is waiting for routing; the routing sweep selects these through
  ``ix_incident_routing_pending``.
* ``incident.assigned_at``: when the current assignment was made. The Escalation_Service runs
  the acknowledgement SLA from it, and a reassignment (ownership dispute, Requirement 8.7)
  moves it; the repair SLA keeps running from ``verified_at``.
* ``incident_assignment``: one row per assignment of an Incident to an Authority, with the
  method (``roadfix_common.domain.AssignmentMethod``), the previous Authority, the matched
  Road_Segment and its distance for a Routing_Engine assignment, and who made it. The
  auto-assignment rate (6.11) counts Incidents whose only assignment is a Routing_Engine one;
  ownership dispute resolution (6.8) adds a row with the previous Authority.

Existing Incidents get NULL in both columns. Existing assigned Incidents have no history row
(none exist before the Routing_Engine).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from roadfix_common.domain.enums import AssignmentMethod, IncidentStatus

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def upgrade() -> None:
    op.add_column(
        "incident",
        sa.Column(
            "routed_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="When the Routing_Engine evaluated the verified Incident; NULL while pending (6.2)",
        ),
    )
    op.add_column(
        "incident",
        sa.Column(
            "assigned_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="Start of the current assignment; the acknowledgement SLA runs from it (8.2, 8.7)",
        ),
    )
    op.create_check_constraint(
        op.f("ck_incident_assigned_at_authority"), "incident", "assigned_at IS NULL OR authority_id IS NOT NULL"
    )
    op.create_index(
        op.f("ix_incident_routing_pending"),
        "incident",
        ["verified_at"],
        postgresql_where=sa.text(f"status = {_literal(IncidentStatus.VERIFIED.value)} AND routed_at IS NULL"),
    )
    op.create_index(op.f("ix_incident_verified_at"), "incident", ["verified_at"])

    op.create_table(
        "incident_assignment",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=False),
        sa.Column(
            "previous_authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=True
        ),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column(
            "road_segment_id", sa.Text(), sa.ForeignKey("road_segment.id", ondelete="RESTRICT"), nullable=True
        ),
        sa.Column("distance_m", sa.Numeric(8, 3), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assigned_by", sa.Text(), nullable=False),
        sa.CheckConstraint(_in("method", [m.value for m in AssignmentMethod]), name="method"),
        sa.CheckConstraint("char_length(assigned_by) BETWEEN 1 AND 255", name="assigned_by_length"),
        sa.CheckConstraint("distance_m IS NULL OR distance_m >= 0", name="distance_non_negative"),
        sa.CheckConstraint(
            f"method <> {_literal(AssignmentMethod.ROUTING_ENGINE.value)}"
            " OR (road_segment_id IS NOT NULL AND distance_m IS NOT NULL)",
            name="routing_engine_match",
        ),
        sa.CheckConstraint(
            "previous_authority_id IS NULL OR previous_authority_id <> authority_id", name="authority_changes"
        ),
    )
    op.create_index(
        op.f("ix_incident_assignment_incident_id_assigned_at"), "incident_assignment", ["incident_id", "assigned_at"]
    )
    op.create_index(op.f("ix_incident_assignment_authority_id"), "incident_assignment", ["authority_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_incident_assignment_authority_id"), table_name="incident_assignment")
    op.drop_index(op.f("ix_incident_assignment_incident_id_assigned_at"), table_name="incident_assignment")
    op.drop_table("incident_assignment")
    op.drop_index(op.f("ix_incident_verified_at"), table_name="incident")
    op.drop_index(op.f("ix_incident_routing_pending"), table_name="incident")
    op.drop_constraint(op.f("ck_incident_assigned_at_authority"), "incident", type_="check")
    op.drop_column("incident", "assigned_at")
    op.drop_column("incident", "routed_at")
