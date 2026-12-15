"""Work_Orders: repair jobs of 1 to 100 Incidents assigned to an in-house team or Contractor.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-19

Requirements 10.1, 10.2, 10.8, 18.5 and 24.11. This revision adds:

* ``work_order``: created by a Roads_Manager for the Roads_Manager's Authority with status
  ``open`` (``roadfix_common.domain.WorkOrderStatus``). ``contractor_id`` is the assignee: an
  in-house team (a ``contractor`` row with ``is_in_house``, owned by the same Authority) or an
  accredited Contractor. ``accreditation_id`` is the ``contractor_accreditation`` row that
  covered the assignment date of a Contractor (10.2); it is NULL for an in-house team.
  ``work_package_id`` is the work package the Work_Order was created for, if any; creating it
  closes the package, so at most one Work_Order exists per package. ``config_snapshot`` and
  ``config_version`` hold the Authority configuration in force at creation (18.5).
  ``closed_at`` and ``closed_by`` are set together when the Work_Order is closed (10.7, task
  10.2).
* ``work_order_line``: one row per Incident on the Work_Order, in selection order
  (``position`` 1 to 100). Repair records and costs per Incident (10.3-10.9) belong here.
  An Incident may be on at most one open Work_Order; the Work_Order_Service checks this with
  the Incidents locked ``FOR UPDATE``.
* ``incident.auto_verified_awaiting_confirmation``: the "auto-verified, awaiting confirmation"
  mark (glossary; Requirements 24.10-24.12). The Fusion_Engine (task 19) sets it when it
  auto-verifies an Incident and clears it when a Triage_Officer confirms the Incident. A
  marked Incident cannot be put on a Work_Order (24.11). Existing Incidents are unmarked.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.domain.enums import WorkOrderStatus
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_INCIDENTS = 100


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


CLOSED = _literal(WorkOrderStatus.CLOSED.value)


def upgrade() -> None:
    op.add_column(
        "incident",
        sa.Column(
            "auto_verified_awaiting_confirmation",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
            comment='"auto-verified, awaiting confirmation" (24.10-24.12); excluded from Work_Orders (24.11)',
        ),
    )
    op.create_table(
        "work_order",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=False),
        sa.Column(
            "status", sa.Text(), nullable=False, server_default=sa.text(_literal(WorkOrderStatus.OPEN.value))
        ),
        sa.Column(
            "contractor_id",
            sa.Uuid(),
            sa.ForeignKey("contractor.id", ondelete="RESTRICT"),
            nullable=False,
            comment="Assigned in-house team or Contractor (10.1)",
        ),
        sa.Column(
            "accreditation_id",
            sa.Uuid(),
            sa.ForeignKey("contractor_accreditation.id", ondelete="RESTRICT"),
            nullable=True,
            comment="Accreditation covering the assignment date; NULL for an in-house team (10.2)",
        ),
        sa.Column(
            "work_package_id",
            sa.Uuid(),
            sa.ForeignKey("work_package.id", ondelete="RESTRICT"),
            nullable=True,
            unique=True,
            comment="Work package the Work_Order was created for (10.1)",
        ),
        sa.Column("config_snapshot", postgresql.JSONB(), nullable=False, comment="Configuration in force at creation (18.5)"),
        sa.Column("config_version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False, comment="Roads_Manager account"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_by", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("status", [s.value for s in WorkOrderStatus]), name="status"),
        sa.CheckConstraint("jsonb_typeof(config_snapshot) = 'object'", name="config_snapshot_object"),
        sa.CheckConstraint("config_version >= 0", name="config_version_non_negative"),
        sa.CheckConstraint("char_length(created_by) BETWEEN 1 AND 255", name="created_by_length"),
        sa.CheckConstraint("char_length(closed_by) BETWEEN 1 AND 255", name="closed_by_length"),
        sa.CheckConstraint(
            f"(status = {CLOSED}) = (closed_at IS NOT NULL) AND (closed_at IS NULL) = (closed_by IS NULL)",
            name="closed_presence",
        ),
        sa.CheckConstraint("closed_at IS NULL OR closed_at >= created_at", name="closed_after_created"),
    )
    op.create_index(op.f("ix_work_order_authority_id_status"), "work_order", ["authority_id", "status"])
    op.create_index(op.f("ix_work_order_contractor_id_status"), "work_order", ["contractor_id", "status"])
    op.create_table(
        "work_order_line",
        sa.Column("work_order_id", sa.Uuid(), sa.ForeignKey("work_order.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("position", sa.SmallInteger(), nullable=False, comment="Selection order, from 1"),
        sa.CheckConstraint(f"position BETWEEN 1 AND {MAX_INCIDENTS}", name="position_range"),
        sa.UniqueConstraint("work_order_id", "position", name=op.f("uq_work_order_line_position")),
    )
    op.create_index(op.f("ix_work_order_line_incident_id"), "work_order_line", ["incident_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_work_order_line_incident_id"), table_name="work_order_line")
    op.drop_table("work_order_line")
    op.drop_index(op.f("ix_work_order_contractor_id_status"), table_name="work_order")
    op.drop_index(op.f("ix_work_order_authority_id_status"), table_name="work_order")
    op.drop_table("work_order")
    op.drop_column("incident", "auto_verified_awaiting_confirmation")
