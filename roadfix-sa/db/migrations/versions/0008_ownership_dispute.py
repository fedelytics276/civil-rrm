"""Ownership disputes and their notification outbox.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-15

Requirements 6.6-6.10. This revision adds:

* ``ownership_dispute``: one row per dispute raised by a Triage_Officer of the Authority
  assigned to an Incident, with the disputing Authority and Triage_Officer, the proposed
  owning Authority, the 1-500 character reason, the Road_Segment matched at the time and the
  creation timestamp. ``status`` is ``open`` until a War_Room_Operator resolves it as
  ``reassigned`` (6.8) or ``confirmed`` (6.9). At most one open dispute per Incident
  (``uq_ownership_dispute_open_incident``, 6.7). ``ix_ownership_dispute_open_created_at``
  serves the War_Room dispute queue and the 5-working-day escalation sweep (6.10).
* ``ownership_dispute_notification``: a durable outbox of the notifications a dispute owes
  (War_Room on creation, 6.6; previous and new Authority on reassignment, 6.8; disputing
  Authority on confirmation, 6.9). A row is written in the same transaction as the dispute
  change and marked ``delivered_at`` once the notifier accepts it, so a notification is never
  lost between commit and delivery. ``ix_ownership_dispute_notification_pending`` serves the
  delivery sweep.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from roadfix_common.domain.enums import (
    DisputeNotificationRecipient,
    OwnershipDisputeResolution,
    OwnershipDisputeStatus,
)

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


OPEN = _literal(OwnershipDisputeStatus.OPEN.value)
RESOLVED = _literal(OwnershipDisputeStatus.RESOLVED.value)
CONFIRMED = _literal(OwnershipDisputeResolution.CONFIRMED.value)
REASSIGNED = _literal(OwnershipDisputeResolution.REASSIGNED.value)
WAR_ROOM = _literal(DisputeNotificationRecipient.WAR_ROOM.value)


def _authority_fk(name: str, *, nullable: bool) -> sa.Column:
    return sa.Column(name, sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "ownership_dispute",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), nullable=False),
        _authority_fk("disputing_authority_id", nullable=False),
        sa.Column("disputed_by", sa.Text(), nullable=False, comment="Triage_Officer user account identifier"),
        _authority_fk("proposed_authority_id", nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "road_segment_id",
            sa.Text(),
            sa.ForeignKey("road_segment.id", ondelete="RESTRICT"),
            nullable=True,
            comment="Road_Segment matched to the Incident when the dispute was raised (6.8)",
        ),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text(OPEN)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolution", sa.Text(), nullable=True),
        _authority_fk("resolved_authority_id", nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("status", [s.value for s in OwnershipDisputeStatus]), name="status"),
        sa.CheckConstraint(_in("resolution", [r.value for r in OwnershipDisputeResolution]), name="resolution"),
        sa.CheckConstraint("char_length(reason) BETWEEN 1 AND 500", name="reason_length"),
        sa.CheckConstraint("char_length(disputed_by) BETWEEN 1 AND 255", name="disputed_by_length"),
        sa.CheckConstraint("char_length(resolved_by) BETWEEN 1 AND 255", name="resolved_by_length"),
        sa.CheckConstraint("proposed_authority_id <> disputing_authority_id", name="proposed_differs"),
        sa.CheckConstraint(
            f"(status = {OPEN} AND resolution IS NULL AND resolved_authority_id IS NULL"
            " AND resolved_at IS NULL AND resolved_by IS NULL)"
            f" OR (status = {RESOLVED} AND resolution IS NOT NULL AND resolved_authority_id IS NOT NULL"
            " AND resolved_at IS NOT NULL AND resolved_by IS NOT NULL)",
            name="resolution_complete",
        ),
        sa.CheckConstraint(
            f"resolution IS NULL OR (resolution = {CONFIRMED}) = (resolved_authority_id = disputing_authority_id)",
            name="resolution_authority",
        ),
        sa.CheckConstraint("resolved_at IS NULL OR resolved_at >= created_at", name="resolved_after_created"),
    )
    op.create_index(
        op.f("uq_ownership_dispute_open_incident"),
        "ownership_dispute",
        ["incident_id"],
        unique=True,
        postgresql_where=sa.text(f"status = {OPEN}"),
    )
    op.create_index(
        op.f("ix_ownership_dispute_open_created_at"),
        "ownership_dispute",
        ["created_at"],
        postgresql_where=sa.text(f"status = {OPEN}"),
    )
    op.create_index(op.f("ix_ownership_dispute_incident_id"), "ownership_dispute", ["incident_id"])

    op.create_table(
        "ownership_dispute_notification",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "dispute_id", sa.Uuid(), sa.ForeignKey("ownership_dispute.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("recipient", sa.Text(), nullable=False),
        _authority_fk("authority_id", nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("recipient", [r.value for r in DisputeNotificationRecipient]), name="recipient"),
        sa.CheckConstraint(f"(recipient = {WAR_ROOM}) = (authority_id IS NULL)", name="recipient_authority"),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        sa.CheckConstraint("delivered_at IS NULL OR delivered_at >= created_at", name="delivered_after_created"),
        sa.CheckConstraint("char_length(last_error) <= 1000", name="last_error_length"),
    )
    op.create_index(
        op.f("ix_ownership_dispute_notification_pending"),
        "ownership_dispute_notification",
        ["created_at"],
        postgresql_where=sa.text("delivered_at IS NULL"),
    )
    op.create_index(
        op.f("ix_ownership_dispute_notification_dispute_id"), "ownership_dispute_notification", ["dispute_id"]
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_ownership_dispute_notification_dispute_id"), table_name="ownership_dispute_notification"
    )
    op.drop_index(op.f("ix_ownership_dispute_notification_pending"), table_name="ownership_dispute_notification")
    op.drop_table("ownership_dispute_notification")
    op.drop_index(op.f("ix_ownership_dispute_incident_id"), table_name="ownership_dispute")
    op.drop_index(op.f("ix_ownership_dispute_open_created_at"), table_name="ownership_dispute")
    op.drop_index(op.f("uq_ownership_dispute_open_incident"), table_name="ownership_dispute")
    op.drop_table("ownership_dispute")
