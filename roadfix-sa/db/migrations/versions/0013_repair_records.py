"""Repair records, Repair_Evidence, Work_Order closure, cold-mix follow-ups and planned closures.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-20

Requirements 10.3-10.7, 10.9, 10.11 and 26.10. This revision adds:

* ``repair_record``: the Field_App record of one Incident on a Work_Order (10.3): arrival
  time, approved repair method (``roadfix_common.domain.RepairMethod``, 10.5), materials and
  crew (JSON arrays), area repaired (0.01 to 1,000.00 m2), the device time the record was made
  and a digest of its content (a re-sent identical record changes nothing). One record per
  Work_Order line; a later sync replaces it.
* ``repair_evidence_photo``: the before and after photos of a repair record
  (``RepairEvidenceKind``) with the GPS location and capture timestamp embedded by the in-app
  camera; the bytes live in object storage under ``storage_key``. Close checks both photos
  exist, lie within 30 m of the Incident and are in timestamp order (10.4).
* ``work_order_line.repair_cost``: the repair cost per Incident in Rand, 0.00 to
  9,999,999.99, set when the Work_Order is closed (10.7, 10.9).
* ``incident.follow_up_of_incident_id``: the original Incident of a follow-up Incident created
  for permanent repair when a Work_Order is closed with a temporary cold-mix repair (10.6).
* ``incident_assignment.method`` also allows ``cold-mix follow-up``: the follow-up is assigned
  to the original Incident's Authority.
* ``planned_closure``: a planned lane or road closure on a Work_Order (10.11) with a
  Road_Segment and a start and end time; the end must be later than the start (26.10). The
  Waze_Connector (task 24.3) publishes and removes them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.db import wgs84_geometry
from roadfix_common.domain.enums import (
    AssignmentMethod,
    RepairEvidenceKind,
    RepairMethod,
)
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_MATERIALS = 20
MAX_CREW = 50
MAX_REPAIR_COST = "9999999.99"
SHA256_BYTES = 32
_ASSIGNMENT_METHODS_0007 = ("routing engine", "war room", "ownership dispute")


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def _array(column: str, maximum: int) -> str:
    return f"jsonb_typeof({column}) = 'array' AND jsonb_array_length({column}) BETWEEN 1 AND {maximum}"


def _assignment_method_check(values: Sequence[str]) -> None:
    op.drop_constraint(op.f("ck_incident_assignment_method"), "incident_assignment", type_="check")
    op.create_check_constraint(op.f("ck_incident_assignment_method"), "incident_assignment", _in("method", values))


def upgrade() -> None:
    op.add_column(
        "work_order_line",
        sa.Column("repair_cost", sa.Numeric(9, 2), nullable=True, comment="Repair cost in Rand, set on close (10.7)"),
    )
    op.create_check_constraint(
        op.f("ck_work_order_line_repair_cost_range"),
        "work_order_line",
        f"repair_cost BETWEEN 0 AND {MAX_REPAIR_COST}",
    )
    op.add_column(
        "incident",
        sa.Column(
            "follow_up_of_incident_id",
            sa.Uuid(),
            sa.ForeignKey("incident.id", ondelete="RESTRICT", name=op.f("fk_incident_follow_up_of_incident_id_incident")),
            nullable=True,
            comment="Original Incident of a cold-mix follow-up for permanent repair (10.6)",
        ),
    )
    op.create_check_constraint(
        op.f("ck_incident_follow_up_not_self"), "incident", "follow_up_of_incident_id <> id"
    )
    op.create_index(
        op.f("ix_incident_follow_up_of_incident_id"),
        "incident",
        ["follow_up_of_incident_id"],
        postgresql_where=sa.text("follow_up_of_incident_id IS NOT NULL"),
    )
    _assignment_method_check([m.value for m in AssignmentMethod])

    op.create_table(
        "repair_record",
        sa.Column("work_order_id", sa.Uuid(), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), primary_key=True),
        sa.Column("arrived_at", sa.DateTime(timezone=True), nullable=False, comment="Crew arrival time (10.3)"),
        sa.Column("repair_method", sa.Text(), nullable=False, comment="Approved repair method (10.5)"),
        sa.Column("materials", postgresql.JSONB(), nullable=False),
        sa.Column("area_m2", sa.Numeric(6, 2), nullable=False, comment="Area repaired in square metres"),
        sa.Column("crew", postgresql.JSONB(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=True, comment="Device time of the record"),
        sa.Column("record_digest", postgresql.BYTEA(), nullable=False, comment="SHA-256 of the record content"),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("synced_by", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["work_order_id", "incident_id"],
            ["work_order_line.work_order_id", "work_order_line.incident_id"],
            name=op.f("fk_repair_record_work_order_line"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_in("repair_method", [m.value for m in RepairMethod]), name="repair_method"),
        sa.CheckConstraint(_array("materials", MAX_MATERIALS), name="materials_array"),
        sa.CheckConstraint(_array("crew", MAX_CREW), name="crew_array"),
        sa.CheckConstraint("area_m2 BETWEEN 0.01 AND 1000.00", name="area_range"),
        sa.CheckConstraint(f"octet_length(record_digest) = {SHA256_BYTES}", name="record_digest_sha256"),
        sa.CheckConstraint("char_length(synced_by) BETWEEN 1 AND 255", name="synced_by_length"),
    )
    op.create_table(
        "repair_evidence_photo",
        sa.Column("work_order_id", sa.Uuid(), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.Text(), primary_key=True),
        sa.Column("storage_key", sa.Text(), nullable=False, unique=True),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", postgresql.BYTEA(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False, comment="Embedded capture timestamp"),
        sa.Column("location", wgs84_geometry("POINT"), nullable=False, comment="Embedded GPS location"),
        sa.ForeignKeyConstraint(
            ["work_order_id", "incident_id"],
            ["repair_record.work_order_id", "repair_record.incident_id"],
            name=op.f("fk_repair_evidence_photo_repair_record"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_in("kind", [k.value for k in RepairEvidenceKind]), name="kind"),
        sa.CheckConstraint("char_length(storage_key) BETWEEN 1 AND 512", name="storage_key_length"),
        sa.CheckConstraint("char_length(content_type) BETWEEN 1 AND 100", name="content_type_length"),
        sa.CheckConstraint("byte_size > 0", name="byte_size_positive"),
        sa.CheckConstraint(f"octet_length(sha256) = {SHA256_BYTES}", name="sha256_length"),
    )
    op.create_table(
        "planned_closure",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("work_order_id", sa.Uuid(), sa.ForeignKey("work_order.id", ondelete="RESTRICT"), nullable=False),
        sa.Column(
            "road_segment_id", sa.Text(), sa.ForeignKey("road_segment.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_by", sa.Text(), nullable=False),
        sa.CheckConstraint("ends_at > starts_at", name="ends_after_start"),
        sa.CheckConstraint("char_length(recorded_by) BETWEEN 1 AND 255", name="recorded_by_length"),
    )
    op.create_index(op.f("ix_planned_closure_work_order_id"), "planned_closure", ["work_order_id"])
    op.create_index(op.f("ix_planned_closure_ends_at"), "planned_closure", ["ends_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_planned_closure_ends_at"), table_name="planned_closure")
    op.drop_index(op.f("ix_planned_closure_work_order_id"), table_name="planned_closure")
    op.drop_table("planned_closure")
    op.drop_table("repair_evidence_photo")
    op.drop_table("repair_record")
    op.execute(
        "DELETE FROM incident_assignment WHERE method = " + _literal(AssignmentMethod.COLD_MIX_FOLLOW_UP.value)
    )
    _assignment_method_check(_ASSIGNMENT_METHODS_0007)
    op.drop_index(op.f("ix_incident_follow_up_of_incident_id"), table_name="incident")
    op.drop_constraint(op.f("ck_incident_follow_up_not_self"), "incident", type_="check")
    op.drop_column("incident", "follow_up_of_incident_id")
    op.drop_constraint(op.f("ck_work_order_line_repair_cost_range"), "work_order_line", type_="check")
    op.drop_column("work_order_line", "repair_cost")
