"""QA_Service: inspection selection and results, Warranty_Periods, rework at R0 and repair audits.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-21

Requirements 11.1-11.8 and 23.4. This revision adds:

* ``qa_work_order``: one row per closed Work_Order the QA_Service has processed (11.1, 11.2),
  with the inspection sample rate applied (the Work_Order's configuration snapshot, 18.5). The
  ``WorkOrderClosed`` event is not delivered durably, so a sweep processes every closed
  Work_Order without a row; the row makes processing idempotent.
* ``inspection``: an independent inspection of one repaired Incident on a Work_Order
  (``roadfix_common.domain.InspectionStatus``): every High and Critical repair, and Low and
  Medium repairs drawn at the sample rate (``InspectionSelection``). ``due_at`` is 10 working
  days after the Work_Order closure (11.6); ``overdue_marked_at`` is the "inspection overdue"
  mark shown on the Authority_Dashboard and ``overdue_notified_at`` records the delivery of the
  Roads_Manager notification (a durable outbox on the row). A result records the Inspector,
  the date and, for a failure, the reason (11.3, 11.4).
* ``inspection_failure_photo``: the 1 to 10 in-app photos (GPS location and capture timestamp
  embedded) of a failed inspection (11.4); bytes in object storage under ``storage_key``.
* ``warranty``: the Warranty_Period of one repair (Incident on a Work_Order), started on the
  Work_Order closure date when the repair was not selected for inspection (11.2) or on the
  date of the pass decision (11.3). ``expires_on`` is ``starts_on`` plus ``period_months``,
  the Warranty_Period configured when it started (11.7). ``location`` copies the Incident
  location for the warranty rework search (GiST on geography).
* ``rework_assignment``: an Incident to be repaired by the original Contractor or in-house team
  at R0 (``ReworkCause``): reopened after a failed inspection (11.4), or a new Incident linked
  to the most recent repair still under warranty within the merge distance (11.7). At most one
  open (not completed) rework per Incident. The Work_Order_Service refuses to put the Incident
  on a Work_Order for another assignee and refuses a non-zero repair cost on close; the
  QA_Service completes the rework when that Work_Order is closed.
* ``incident.warranty_checked_at``: when the QA_Service checked a new Incident for warranty
  rework linkage (11.7); NULL means not yet checked, which the linkage sweep picks up.
  Incidents existing before this revision are marked checked (no warranty existed).
* ``repair_audit_selection``: the QA_Service decision, at 6 and 12 months after the start of a
  Warranty_Period, whether to request a drone repair audit (23.4), and when the request was
  handed to the Flight_Request service (task 23).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.db import wgs84_geometry
from roadfix_common.domain.enums import (
    InspectionSelection,
    InspectionStatus,
    ReworkCause,
    Severity,
    WarrantyStartCause,
)
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_FAILURE_PHOTOS = 10
MAX_FAILURE_REASON = 1000
SHA256_BYTES = 32
REPAIR_AUDIT_MILESTONES = (6, 12)


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def _line_fk(name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["work_order_id", "incident_id"],
        ["work_order_line.work_order_id", "work_order_line.incident_id"],
        name=op.f(name),
        ondelete="RESTRICT",
    )


def _authority() -> sa.Column:
    return sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=False)


def _contractor(comment: str) -> sa.Column:
    return sa.Column(
        "contractor_id", sa.Uuid(), sa.ForeignKey("contractor.id", ondelete="RESTRICT"), nullable=False, comment=comment
    )


PENDING = _literal(InspectionStatus.PENDING.value)
FAILED = _literal(InspectionStatus.FAILED.value)
PASSED_START = _literal(WarrantyStartCause.INSPECTION_PASSED.value)
FAILED_INSPECTION = _literal(ReworkCause.FAILED_INSPECTION.value)
WARRANTY_CLAIM = _literal(ReworkCause.WARRANTY_CLAIM.value)


def _create_qa_work_order() -> None:
    op.create_table(
        "qa_work_order",
        sa.Column("work_order_id", sa.Uuid(), sa.ForeignKey("work_order.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "sample_rate_pct", sa.Numeric(5, 2), nullable=False, comment="Inspection sample rate applied (11.1, 18.5)"
        ),
        sa.Column("config_version", sa.Integer(), nullable=False),
        sa.Column("selected_count", sa.SmallInteger(), nullable=False),
        sa.Column("closed_count", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint("sample_rate_pct BETWEEN 0 AND 100", name="sample_rate_range"),
        sa.CheckConstraint("selected_count >= 0 AND closed_count >= 0", name="counts_non_negative"),
    )


def _create_inspection() -> None:
    op.create_table(
        "inspection",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("work_order_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        _authority(),
        _contractor("In-house team or Contractor that did the repair"),
        sa.Column("severity", sa.Text(), nullable=True),
        sa.Column("selection", sa.Text(), nullable=False, comment="Why the repair was selected (11.1)"),
        sa.Column("selected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("work_order_closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False, comment="10 working days after closure (11.6)"),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text(PENDING)),
        sa.Column("result_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("inspector", sa.Text(), nullable=True, comment="Inspector account (11.3, 11.4)"),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("overdue_marked_at", sa.DateTime(timezone=True), nullable=True, comment='"inspection overdue" (11.6)'),
        sa.Column("overdue_notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("overdue_notify_error", sa.Text(), nullable=True),
        _line_fk("fk_inspection_work_order_line"),
        sa.UniqueConstraint("work_order_id", "incident_id", name=op.f("uq_inspection_work_order_id_incident_id")),
        sa.CheckConstraint(_in("status", [s.value for s in InspectionStatus]), name="status"),
        sa.CheckConstraint(_in("selection", [s.value for s in InspectionSelection]), name="selection"),
        sa.CheckConstraint(_in("severity", [s.value for s in Severity]), name="severity"),
        sa.CheckConstraint(
            f"(status = {PENDING}) = (result_at IS NULL) AND (result_at IS NULL) = (inspector IS NULL)",
            name="result_presence",
        ),
        sa.CheckConstraint(f"(status = {FAILED}) = (failure_reason IS NOT NULL)", name="failure_reason_presence"),
        sa.CheckConstraint(f"char_length(failure_reason) BETWEEN 1 AND {MAX_FAILURE_REASON}", name="failure_reason_length"),
        sa.CheckConstraint("char_length(inspector) BETWEEN 1 AND 255", name="inspector_length"),
        sa.CheckConstraint("due_at > work_order_closed_at", name="due_after_closure"),
        sa.CheckConstraint("overdue_notified_at IS NULL OR overdue_marked_at IS NOT NULL", name="notified_after_mark"),
    )
    op.create_index(op.f("ix_inspection_incident_id"), "inspection", ["incident_id"])
    op.create_index(
        op.f("ix_inspection_pending_due_at"), "inspection", ["due_at"], postgresql_where=sa.text(f"status = {PENDING}")
    )
    op.create_index(
        op.f("ix_inspection_authority_overdue"),
        "inspection",
        ["authority_id", "due_at"],
        postgresql_where=sa.text(f"status = {PENDING} AND overdue_marked_at IS NOT NULL"),
    )
    op.create_table(
        "inspection_failure_photo",
        sa.Column("inspection_id", sa.Uuid(), sa.ForeignKey("inspection.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("position", sa.SmallInteger(), primary_key=True),
        sa.Column("storage_key", sa.Text(), nullable=False, unique=True),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", postgresql.BYTEA(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False, comment="Embedded capture timestamp"),
        sa.Column("location", wgs84_geometry("POINT"), nullable=False, comment="Embedded GPS location"),
        sa.CheckConstraint(f"position BETWEEN 1 AND {MAX_FAILURE_PHOTOS}", name="position_range"),
        sa.CheckConstraint("char_length(storage_key) BETWEEN 1 AND 512", name="storage_key_length"),
        sa.CheckConstraint("char_length(content_type) BETWEEN 1 AND 100", name="content_type_length"),
        sa.CheckConstraint("byte_size > 0", name="byte_size_positive"),
        sa.CheckConstraint(f"octet_length(sha256) = {SHA256_BYTES}", name="sha256_length"),
    )


def _create_warranty() -> None:
    op.create_table(
        "warranty",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("work_order_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        _authority(),
        _contractor("In-house team or Contractor that did the repair"),
        sa.Column("start_cause", sa.Text(), nullable=False),
        sa.Column(
            "inspection_id", sa.Uuid(), sa.ForeignKey("inspection.id", ondelete="RESTRICT"), nullable=True, unique=True
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False, comment="Closure date (11.2) or pass decision date (11.3)"),
        sa.Column("period_months", sa.SmallInteger(), nullable=False, comment="Warranty_Period when it started (11.7)"),
        sa.Column("expires_on", sa.Date(), nullable=False, comment="starts_on plus period_months; expired from this date"),
        sa.Column("config_version", sa.Integer(), nullable=False),
        sa.Column("location", wgs84_geometry("POINT"), nullable=False, comment="Incident location"),
        _line_fk("fk_warranty_work_order_line"),
        sa.UniqueConstraint("work_order_id", "incident_id", name=op.f("uq_warranty_work_order_id_incident_id")),
        sa.CheckConstraint(_in("start_cause", [c.value for c in WarrantyStartCause]), name="start_cause"),
        sa.CheckConstraint(f"(start_cause = {PASSED_START}) = (inspection_id IS NOT NULL)", name="inspection_presence"),
        sa.CheckConstraint("period_months BETWEEN 1 AND 60", name="period_range"),
        sa.CheckConstraint("expires_on > starts_on", name="expires_after_start"),
        sa.CheckConstraint("config_version >= 0", name="config_version_non_negative"),
    )
    op.create_index(op.f("ix_warranty_incident_id"), "warranty", ["incident_id"])
    op.create_index(op.f("ix_warranty_authority_id_starts_on"), "warranty", ["authority_id", "starts_on"])
    op.create_index(op.f("ix_warranty_contractor_id_starts_on"), "warranty", ["contractor_id", "starts_on"])
    op.create_index(op.f("ix_warranty_starts_on"), "warranty", ["starts_on"])
    op.create_index(
        op.f("ix_warranty_location_geography"), "warranty", [sa.text("(location::geography)")], postgresql_using="gist"
    )


def _create_rework_assignment() -> None:
    op.create_table(
        "rework_assignment",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), nullable=False),
        _authority(),
        _contractor("The original Contractor or in-house team, who reworks at R0"),
        sa.Column("cause", sa.Text(), nullable=False),
        sa.Column("inspection_id", sa.Uuid(), sa.ForeignKey("inspection.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("warranty_id", sa.Uuid(), sa.ForeignKey("warranty.id", ondelete="RESTRICT"), nullable=True),
        sa.Column(
            "original_work_order_id",
            sa.Uuid(),
            sa.ForeignKey("work_order.id", ondelete="RESTRICT"),
            nullable=False,
            comment="Work_Order of the original repair",
        ),
        sa.Column("repair_cost", sa.Numeric(9, 2), nullable=False, server_default=sa.text("0"), comment="Always R0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("completed_work_order_id", sa.Uuid(), sa.ForeignKey("work_order.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(_in("cause", [c.value for c in ReworkCause]), name="cause"),
        sa.CheckConstraint(
            f"(cause = {FAILED_INSPECTION}) = (inspection_id IS NOT NULL)"
            f" AND (cause = {WARRANTY_CLAIM}) = (warranty_id IS NOT NULL)",
            name="cause_link",
        ),
        sa.CheckConstraint("repair_cost = 0", name="repair_cost_zero"),
        sa.CheckConstraint("(completed_work_order_id IS NULL) = (completed_at IS NULL)", name="completed_presence"),
        sa.CheckConstraint("char_length(created_by) BETWEEN 1 AND 255", name="created_by_length"),
    )
    op.create_index(
        op.f("uq_rework_assignment_open_incident"),
        "rework_assignment",
        ["incident_id"],
        unique=True,
        postgresql_where=sa.text("completed_work_order_id IS NULL"),
    )
    op.create_index(op.f("ix_rework_assignment_warranty_id"), "rework_assignment", ["warranty_id"])


def _create_repair_audit_selection() -> None:
    milestones = ", ".join(str(m) for m in REPAIR_AUDIT_MILESTONES)
    op.create_table(
        "repair_audit_selection",
        sa.Column("warranty_id", sa.Uuid(), sa.ForeignKey("warranty.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("milestone_months", sa.SmallInteger(), primary_key=True, comment="6 or 12 months into the warranty"),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("selected", sa.Boolean(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=True, comment="Handed to the Flight_Request service"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint(f"milestone_months IN ({milestones})", name="milestone"),
        sa.CheckConstraint("requested_at IS NULL OR selected", name="requested_only_if_selected"),
    )
    op.create_index(
        op.f("ix_repair_audit_selection_undelivered"),
        "repair_audit_selection",
        ["decided_at"],
        postgresql_where=sa.text("selected AND requested_at IS NULL"),
    )


def upgrade() -> None:
    _create_qa_work_order()
    _create_inspection()
    _create_warranty()
    _create_rework_assignment()
    _create_repair_audit_selection()
    op.add_column(
        "incident",
        sa.Column(
            "warranty_checked_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="Checked for warranty rework linkage (11.7); NULL until checked",
        ),
    )
    op.execute("UPDATE incident SET warranty_checked_at = created_at")
    op.create_index(
        op.f("ix_incident_warranty_unchecked"),
        "incident",
        ["created_at"],
        postgresql_where=sa.text("warranty_checked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_incident_warranty_unchecked"), table_name="incident")
    op.drop_column("incident", "warranty_checked_at")
    op.drop_table("repair_audit_selection")
    op.drop_table("rework_assignment")
    op.drop_table("warranty")
    op.drop_table("inspection_failure_photo")
    op.drop_table("inspection")
    op.drop_table("qa_work_order")
