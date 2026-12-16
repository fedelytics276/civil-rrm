"""Dashboard road length: paved road length per Settlement_Area for the backlog density map.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-26

Requirement 3.11 colours each displayed Geographic_Unit by open backlog per 100 km of paved
road, and assumption 4 of the requirements takes the paved road length from the
Road_Ownership_Map. Measuring Road_Segments against boundary polygons on every drill-down
would not meet the 5-second target (3.13), so the dashboard aggregation worker measures it once
per Settlement_Area and stores it here (``roadfix_dashboard_aggregation.road_length``).

* ``dashboard_road_length``: per Settlement_Area, the length in km of the paved Road_Segments
  inside it (Urban: inside the Municipality boundary and its urban boundary; Rural: inside the
  boundary and outside the urban boundary) and how many segments were measured. Leaf values
  only, by the same composite foreign key as ``dashboard_aggregate``, so a parent's length is
  the sum over its Settlement_Areas through ``geographic_closure``. A Settlement_Area without a
  row (its Municipality has no boundary) has an unknown length.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.domain.enums import GeographicLevel

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def upgrade() -> None:
    level = _literal(GeographicLevel.SETTLEMENT_AREA.value)
    op.create_table(
        "dashboard_road_length",
        sa.Column("settlement_area_id", sa.Text(), primary_key=True),
        sa.Column("settlement_area_level", sa.Text(), nullable=False, server_default=sa.text(level)),
        sa.Column("paved_km", sa.Numeric(12, 3), nullable=False, comment="Paved Road_Segment length inside the area"),
        sa.Column("segment_count", sa.Integer(), nullable=False, comment="Paved Road_Segments measured"),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"settlement_area_level = {level}", name="settlement_area_level"),
        sa.CheckConstraint("paved_km >= 0", name="paved_km_non_negative"),
        sa.CheckConstraint("segment_count >= 0", name="segment_count_non_negative"),
        sa.ForeignKeyConstraint(
            ["settlement_area_id", "settlement_area_level"],
            ["geographic_unit.id", "geographic_unit.level"],
            name=op.f("fk_dashboard_road_length_settlement_area"),
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    op.drop_table("dashboard_road_length")
