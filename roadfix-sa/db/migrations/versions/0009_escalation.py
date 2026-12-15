"""Escalation_Service: acknowledgements, escalation tiers, SLA_Breach and the escalation outbox.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-16

Requirements 6.10, 8.2-8.5 and 8.7. An *assignment* of an Incident is identified by the
Incident, its Authority and ``incident.assigned_at`` (0007). Acknowledgements and escalation
tiers belong to one assignment, so a reassignment (new Authority, new ``assigned_at``) starts
a fresh acknowledgement SLA with no tier reached, and the earlier assignment's rows stay as
history (8.7). This revision adds:

* ``incident_acknowledgement``: the acknowledgement of an assignment by a Triage_Officer or
  Roads_Manager of the assigned Authority (8.2). At most one per assignment.
* ``incident_escalation``: one row per escalation tier reached by an unacknowledged
  assignment (``roadfix_common.domain.EscalationTier``): level 1 Roads_Manager (8.2), level 2
  head of department (8.3), level 3 War_Room escalation queue (8.4). ``due_at`` is
  ``assigned_at`` plus ``level`` acknowledgement SLA periods; at most one row per level and
  assignment.
* ``incident.sla_breach_marked_at`` and ``incident.sla_breach_repair_due_at``: the SLA_Breach
  mark (8.5) and the repair SLA deadline that was missed. Set together, never cleared, so the
  mark persists after repair.
* ``ownership_dispute.escalated_at``: when an open dispute was escalated to the War_Room head
  after 5 working days (6.10).
* ``escalation_notification``: a durable outbox of the notifications the Escalation_Service
  owes, each for exactly one Incident escalation or one dispute escalation. ``cancelled_at``
  is set for a pending notification whose assignment was superseded by a reassignment (8.7).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from roadfix_common.domain.enums import EscalationRecipient, EscalationTier, IncidentStatus, OwnershipDisputeStatus

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def _incident_fk() -> sa.Column:
    return sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id", ondelete="RESTRICT"), nullable=False)


def _authority_fk(name: str, *, nullable: bool) -> sa.Column:
    return sa.Column(name, sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=nullable)


ASSIGNED = _literal(IncidentStatus.ASSIGNED.value)
BREACH_STATUSES = [IncidentStatus.VERIFIED.value, IncidentStatus.ASSIGNED.value, IncidentStatus.SCHEDULED.value]
TIER_LEVEL = " OR ".join(f"(tier = {_literal(t.value)} AND level = {t.level})" for t in EscalationTier)
AUTHORITY_RECIPIENTS = [EscalationRecipient.ROADS_MANAGER.value, EscalationRecipient.HEAD_OF_DEPARTMENT.value]


def upgrade() -> None:
    op.create_table(
        "incident_acknowledgement",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        _incident_fk(),
        _authority_fk("authority_id", nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False, comment="Assignment acknowledged"),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_by", sa.Text(), nullable=False, comment="Triage_Officer or Roads_Manager"),
        sa.CheckConstraint("char_length(acknowledged_by) BETWEEN 1 AND 255", name="acknowledged_by_length"),
        sa.CheckConstraint("acknowledged_at >= assigned_at", name="acknowledged_after_assignment"),
        sa.UniqueConstraint("incident_id", "assigned_at", name="uq_incident_acknowledgement_assignment"),
    )

    op.create_table(
        "incident_escalation",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        _incident_fk(),
        _authority_fk("authority_id", nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False, comment="Assignment escalated"),
        sa.Column("tier", sa.Text(), nullable=False),
        sa.Column("level", sa.SmallInteger(), nullable=False),
        sa.Column("acknowledgement_sla_hours", sa.Integer(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_in("tier", [t.value for t in EscalationTier]), name="tier"),
        sa.CheckConstraint(TIER_LEVEL, name="tier_level"),
        sa.CheckConstraint("acknowledgement_sla_hours BETWEEN 1 AND 720", name="acknowledgement_sla_range"),
        sa.CheckConstraint("due_at > assigned_at AND escalated_at >= due_at", name="escalated_when_due"),
        sa.UniqueConstraint("incident_id", "assigned_at", "level", name="uq_incident_escalation_assignment_level"),
    )
    op.create_index(op.f("ix_incident_escalation_war_room"), "incident_escalation", ["escalated_at"],
                    postgresql_where=sa.text(f"tier = {_literal(EscalationTier.WAR_ROOM.value)}"))

    op.add_column(
        "incident",
        sa.Column(
            "sla_breach_marked_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="When the SLA_Breach was marked (8.5); kept after repair",
        ),
    )
    op.add_column(
        "incident",
        sa.Column(
            "sla_breach_repair_due_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="The repair SLA deadline (verified_at + repair SLA) the SLA_Breach records",
        ),
    )
    op.create_check_constraint(
        op.f("ck_incident_sla_breach_complete"),
        "incident",
        "(sla_breach_marked_at IS NULL) = (sla_breach_repair_due_at IS NULL)",
    )
    op.create_index(
        op.f("ix_incident_sla_breach_pending"),
        "incident",
        ["verified_at"],
        postgresql_where=sa.text(f"sla_breach_marked_at IS NULL AND {_in('status', BREACH_STATUSES)}"),
    )
    op.create_index(
        op.f("ix_incident_sla_breach_marked"),
        "incident",
        ["sla_breach_marked_at"],
        postgresql_where=sa.text("sla_breach_marked_at IS NOT NULL"),
    )
    op.create_index(
        op.f("ix_incident_acknowledgement_pending"),
        "incident",
        ["assigned_at"],
        postgresql_where=sa.text(f"status = {ASSIGNED}"),
    )

    op.add_column(
        "ownership_dispute",
        sa.Column(
            "escalated_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="When the open dispute was escalated to the War_Room head (6.10)",
        ),
    )
    op.create_check_constraint(
        op.f("ck_ownership_dispute_escalated_after_created"),
        "ownership_dispute",
        "escalated_at IS NULL OR escalated_at >= created_at",
    )
    op.create_index(
        op.f("ix_ownership_dispute_escalation_pending"),
        "ownership_dispute",
        ["created_at"],
        postgresql_where=sa.text(
            f"status = {_literal(OwnershipDisputeStatus.OPEN.value)} AND escalated_at IS NULL"
        ),
    )

    op.create_table(
        "escalation_notification",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "incident_escalation_id",
            sa.BigInteger(),
            sa.ForeignKey("incident_escalation.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "ownership_dispute_id", sa.Uuid(), sa.ForeignKey("ownership_dispute.id", ondelete="RESTRICT"), nullable=True
        ),
        sa.Column("recipient", sa.Text(), nullable=False),
        _authority_fk("authority_id", nullable=True),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False, comment="Deadline that triggered it"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("recipient", [r.value for r in EscalationRecipient]), name="recipient"),
        sa.CheckConstraint(
            "(incident_escalation_id IS NULL) <> (ownership_dispute_id IS NULL)", name="one_subject"
        ),
        sa.CheckConstraint(
            f"(ownership_dispute_id IS NOT NULL) = (recipient = {_literal(EscalationRecipient.WAR_ROOM_HEAD.value)})",
            name="dispute_recipient",
        ),
        sa.CheckConstraint(f"({_in('recipient', AUTHORITY_RECIPIENTS)}) = (authority_id IS NOT NULL)",
                           name="recipient_authority"),
        sa.CheckConstraint("delivered_at IS NULL OR cancelled_at IS NULL", name="delivered_or_cancelled"),
        sa.CheckConstraint("delivered_at IS NULL OR delivered_at >= created_at", name="delivered_after_created"),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        sa.CheckConstraint("char_length(last_error) <= 1000", name="last_error_length"),
    )
    op.create_index(
        op.f("ix_escalation_notification_pending"),
        "escalation_notification",
        ["created_at"],
        postgresql_where=sa.text("delivered_at IS NULL AND cancelled_at IS NULL"),
    )
    op.create_index(
        op.f("ix_escalation_notification_incident_escalation_id"),
        "escalation_notification",
        ["incident_escalation_id"],
    )
    op.create_index(
        op.f("ix_escalation_notification_ownership_dispute_id"), "escalation_notification", ["ownership_dispute_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_escalation_notification_ownership_dispute_id"), table_name="escalation_notification")
    op.drop_index(op.f("ix_escalation_notification_incident_escalation_id"), table_name="escalation_notification")
    op.drop_index(op.f("ix_escalation_notification_pending"), table_name="escalation_notification")
    op.drop_table("escalation_notification")
    op.drop_index(op.f("ix_ownership_dispute_escalation_pending"), table_name="ownership_dispute")
    op.drop_constraint(op.f("ck_ownership_dispute_escalated_after_created"), "ownership_dispute", type_="check")
    op.drop_column("ownership_dispute", "escalated_at")
    op.drop_index(op.f("ix_incident_acknowledgement_pending"), table_name="incident")
    op.drop_index(op.f("ix_incident_sla_breach_marked"), table_name="incident")
    op.drop_index(op.f("ix_incident_sla_breach_pending"), table_name="incident")
    op.drop_constraint(op.f("ck_incident_sla_breach_complete"), "incident", type_="check")
    op.drop_column("incident", "sla_breach_repair_due_at")
    op.drop_column("incident", "sla_breach_marked_at")
    op.drop_index(op.f("ix_incident_escalation_war_room"), table_name="incident_escalation")
    op.drop_table("incident_escalation")
    op.drop_table("incident_acknowledgement")
