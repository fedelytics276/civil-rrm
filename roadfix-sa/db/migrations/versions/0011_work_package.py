"""Work packages: groups of open Incidents of one Authority planned together.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-18

Requirements 9.6 and 9.8. This revision adds:

* ``work_package``: created by a Roads_Manager for the Roads_Manager's Authority, with the
  distance (50 m to 5,000 m) within which every pair of member Incidents lies. ``status`` is
  ``open`` from creation; ``closed_at`` is set when the package is closed. An Incident may be
  in at most one open work package; the Risk_Engine's planning service checks this with the
  member Incidents locked ``FOR UPDATE``.
* ``work_package_incident``: the 2 to 200 member Incidents, in selection order
  (``position`` 1 to 200). The member count is checked by the planning service.

The Work_Order_Service (task 10.1) reads a package and its members to create a Work_Order for
it (10.1).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.domain.enums import WorkPackageStatus

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MIN_DISTANCE_M = 50
MAX_DISTANCE_M = 5_000
MAX_INCIDENTS = 200


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


CLOSED = _literal(WorkPackageStatus.CLOSED.value)


def upgrade() -> None:
    op.create_table(
        "work_package",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=False),
        sa.Column(
            "status", sa.Text(), nullable=False, server_default=sa.text(_literal(WorkPackageStatus.OPEN.value))
        ),
        sa.Column(
            "distance_m",
            sa.Integer(),
            nullable=False,
            comment="Roads_Manager-specified distance every pair of member Incidents lies within (9.6)",
        ),
        sa.Column("created_by", sa.Text(), nullable=False, comment="Roads_Manager account"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(_in("status", [s.value for s in WorkPackageStatus]), name="status"),
        sa.CheckConstraint(f"distance_m BETWEEN {MIN_DISTANCE_M} AND {MAX_DISTANCE_M}", name="distance_range"),
        sa.CheckConstraint("char_length(created_by) BETWEEN 1 AND 255", name="created_by_length"),
        sa.CheckConstraint(f"(status = {CLOSED}) = (closed_at IS NOT NULL)", name="closed_at_presence"),
        sa.CheckConstraint("closed_at IS NULL OR closed_at >= created_at", name="closed_after_created"),
    )
    op.create_index(op.f("ix_work_package_authority_id_status"), "work_package", ["authority_id", "status"])
    op.create_table(
        "work_package_incident",
        sa.Column(
            "work_package_id",
            sa.Uuid(),
            sa.ForeignKey("work_package.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("position", sa.SmallInteger(), nullable=False, comment="Selection order, from 1"),
        sa.CheckConstraint(f"position BETWEEN 1 AND {MAX_INCIDENTS}", name="position_range"),
        sa.UniqueConstraint("work_package_id", "position", name=op.f("uq_work_package_incident_position")),
    )
    op.create_index(op.f("ix_work_package_incident_incident_id"), "work_package_incident", ["incident_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_work_package_incident_incident_id"), table_name="work_package_incident")
    op.drop_table("work_package_incident")
    op.drop_index(op.f("ix_work_package_authority_id_status"), table_name="work_package")
    op.drop_table("work_package")
