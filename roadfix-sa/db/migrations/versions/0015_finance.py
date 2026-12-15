"""Finance_Module: financial years, Budget_Allocations, Spend and the one-time budget alerts.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-22

Requirements 12.1-12.9. This revision adds:

* ``authority.financial_year_start_month``: the month the Authority's financial year starts, 4
  (1 April to 31 March) or 7 (1 July to 30 June). No column recorded it before. Existing rows are
  back-filled, and new rows that leave it out get it from the ``authority_financial_year_default``
  trigger, from the Authority type: April for SANRAL and provincial roads departments, July for
  metro road agencies and district and local municipalities (glossary "Financial year" and
  assumption 9: metro road agencies follow their municipality). It is stored per Authority so
  that a sponsor exception is data, not code. Spend keeps the financial year it was recorded in,
  so a later change of the start month does not move recorded Spend.
* ``budget_allocation``: the Rand amount (R0.01 to R999,999,999,999.99, to the cent) of an
  Authority for a financial year (12.1), keyed by the calendar year the financial year starts
  in. ``starts_on``/``ends_on`` record the dates it covered when recorded.
* ``budget_allocation_unit``: the split of a Budget_Allocation across Geographic_Units within
  the Authority jurisdiction (12.2). The Finance_Module checks the jurisdiction and that the
  split sums to at most the Budget_Allocation under a lock on the Authority (12.3, Property 21).
* ``finance_work_order``: one row per closed Work_Order whose Spend was recorded (12.4). The
  ``WorkOrderClosed`` event is not delivered durably, so a sweep records every closed Work_Order
  without a row; the row makes recording idempotent.
* ``spend_line``: the Spend of one Incident on a closed Work_Order: its repair cost (R0.00 for
  warranty rework), area repaired, Contractor, financial year of the closure date and the
  Geographic_Unit of the Incident (Settlement_Area, else Municipality, else Province; NULL while
  unlocated). Every Spend figure is a sum of these rows, so the Spend of an Authority equals the
  sum over its Geographic_Units plus the unlocated Spend by construction (12.9, Property 20).
* ``finance_alert``: the one-time alerts of an Authority and financial year (12.7, 12.8), unique
  per kind; ``finance_notification`` is the delivery outbox, one row per recipient
  (the Authority's Roads_Manager and the War_Room).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from roadfix_common.domain.enums import AuthorityType, FinanceAlertKind, FinanceAlertRecipient

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APRIL = 4
JULY = 7
APRIL_START_TYPES = (AuthorityType.SANRAL, AuthorityType.PROVINCIAL_ROADS_DEPARTMENT)
MIN_FINANCIAL_YEAR = 2000
MAX_FINANCIAL_YEAR = 2100
BUDGET_RANGE = "BETWEEN 0.01 AND 999999999999.99"


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


_DEFAULT_MONTH = f"CASE WHEN {_in('authority_type', APRIL_START_TYPES)} THEN {APRIL} ELSE {JULY} END"

_DEFAULT_FUNCTION = f"""
CREATE FUNCTION authority_financial_year_default() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.financial_year_start_month IS NULL THEN
        NEW.financial_year_start_month := CASE WHEN NEW.{_in("authority_type", APRIL_START_TYPES)}
                                               THEN {APRIL} ELSE {JULY} END;
    END IF;
    RETURN NEW;
END
$$
"""


def _authority() -> sa.Column:
    return sa.Column("authority_id", sa.Text(), sa.ForeignKey("authority.id", ondelete="RESTRICT"), nullable=False)


def _financial_year(comment: str = "Calendar year the financial year starts in") -> sa.Column:
    return sa.Column("financial_year", sa.SmallInteger(), nullable=False, comment=comment)


def _financial_year_check() -> sa.CheckConstraint:
    return sa.CheckConstraint(
        f"financial_year BETWEEN {MIN_FINANCIAL_YEAR} AND {MAX_FINANCIAL_YEAR}", name="financial_year_range"
    )


def _add_financial_year_start_month() -> None:
    op.add_column(
        "authority",
        sa.Column(
            "financial_year_start_month",
            sa.SmallInteger(),
            nullable=True,
            comment="Financial year start month: 4 (April) or 7 (July); defaulted from authority_type",
        ),
    )
    op.execute(f"UPDATE authority SET financial_year_start_month = {_DEFAULT_MONTH}")
    op.alter_column("authority", "financial_year_start_month", nullable=False)
    op.create_check_constraint(
        op.f("ck_authority_financial_year_start_month"),
        "authority",
        f"financial_year_start_month IN ({APRIL}, {JULY})",
    )
    op.execute(_DEFAULT_FUNCTION)
    op.execute(
        "CREATE TRIGGER authority_financial_year_default BEFORE INSERT ON authority FOR EACH ROW"
        " EXECUTE FUNCTION authority_financial_year_default()"
    )


def _create_budget_allocation() -> None:
    op.create_table(
        "budget_allocation",
        _authority(),
        _financial_year(),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False, comment="Budget_Allocation in Rand (12.1)"),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_by", sa.Text(), nullable=False, comment="Roads_Manager account"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("authority_id", "financial_year", name=op.f("pk_budget_allocation")),
        _financial_year_check(),
        sa.CheckConstraint(f"amount {BUDGET_RANGE}", name="amount_range"),
        sa.CheckConstraint("ends_on > starts_on", name="ends_after_start"),
        sa.CheckConstraint("char_length(recorded_by) BETWEEN 1 AND 255", name="recorded_by_length"),
        sa.CheckConstraint("char_length(updated_by) BETWEEN 1 AND 255", name="updated_by_length"),
        sa.CheckConstraint("updated_at >= recorded_at", name="updated_after_recorded"),
    )
    op.create_table(
        "budget_allocation_unit",
        sa.Column("authority_id", sa.Text(), nullable=False),
        _financial_year(),
        sa.Column(
            "geographic_unit_id",
            sa.Text(),
            sa.ForeignKey("geographic_unit.id", ondelete="RESTRICT"),
            nullable=False,
            comment="Within the Authority jurisdiction (12.2)",
        ),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.PrimaryKeyConstraint(
            "authority_id", "financial_year", "geographic_unit_id", name=op.f("pk_budget_allocation_unit")
        ),
        sa.ForeignKeyConstraint(
            ["authority_id", "financial_year"],
            ["budget_allocation.authority_id", "budget_allocation.financial_year"],
            name=op.f("fk_budget_allocation_unit_budget_allocation"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(f"amount {BUDGET_RANGE}", name="amount_range"),
    )


def _create_spend() -> None:
    op.create_table(
        "finance_work_order",
        sa.Column("work_order_id", sa.Uuid(), sa.ForeignKey("work_order.id", ondelete="RESTRICT"), primary_key=True),
        _authority(),
        _financial_year("Financial year containing the closure date (12.4)"),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("total_cost", sa.Numeric(12, 2), nullable=False),
        sa.Column("line_count", sa.SmallInteger(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        _financial_year_check(),
        sa.CheckConstraint("total_cost >= 0", name="total_cost_non_negative"),
        sa.CheckConstraint("line_count BETWEEN 1 AND 100", name="line_count_range"),
    )
    op.create_table(
        "spend_line",
        sa.Column("work_order_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        _authority(),
        sa.Column(
            "contractor_id",
            sa.Uuid(),
            sa.ForeignKey("contractor.id", ondelete="RESTRICT"),
            nullable=False,
            comment="In-house team or Contractor that did the repair",
        ),
        _financial_year("Financial year containing the closure date (12.4)"),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "geographic_unit_id",
            sa.Text(),
            sa.ForeignKey("geographic_unit.id", ondelete="RESTRICT"),
            nullable=True,
            comment="Geographic_Unit of the Incident at recording; NULL while unlocated",
        ),
        sa.Column("repair_cost", sa.Numeric(9, 2), nullable=False, comment="R0.00 for warranty rework"),
        sa.Column("area_m2", sa.Numeric(6, 2), nullable=False),
        sa.PrimaryKeyConstraint("work_order_id", "incident_id", name=op.f("pk_spend_line")),
        sa.ForeignKeyConstraint(
            ["work_order_id", "incident_id"],
            ["work_order_line.work_order_id", "work_order_line.incident_id"],
            name=op.f("fk_spend_line_work_order_line"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["work_order_id"],
            ["finance_work_order.work_order_id"],
            name=op.f("fk_spend_line_finance_work_order"),
            ondelete="RESTRICT",
        ),
        _financial_year_check(),
        sa.CheckConstraint("repair_cost BETWEEN 0.00 AND 9999999.99", name="repair_cost_range"),
        sa.CheckConstraint("area_m2 BETWEEN 0.01 AND 1000.00", name="area_range"),
    )
    op.create_index(op.f("ix_spend_line_authority_id_financial_year"), "spend_line", ["authority_id", "financial_year"])
    op.create_index(
        op.f("ix_spend_line_contractor_id_financial_year"), "spend_line", ["contractor_id", "financial_year"]
    )
    op.create_index(op.f("ix_spend_line_geographic_unit_id"), "spend_line", ["geographic_unit_id", "financial_year"])


def _create_alerts() -> None:
    kinds = [k.value for k in FinanceAlertKind]
    used = _literal(FinanceAlertKind.BUDGET_90_PERCENT_USED.value)
    op.create_table(
        "finance_alert",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("kind", sa.Text(), nullable=False),
        _authority(),
        _financial_year(),
        sa.Column("raised_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("spend", sa.Numeric(16, 2), nullable=False, comment="Spend when raised"),
        sa.Column("budget_allocation", sa.Numeric(14, 2), nullable=True, comment="NULL: no Budget_Allocation"),
        sa.Column("percentage_used", sa.Numeric(18, 1), nullable=True),
        sa.Column(
            "work_order_id",
            sa.Uuid(),
            sa.ForeignKey("work_order.id", ondelete="RESTRICT"),
            nullable=True,
            comment="Closed Work_Order that raised it, if any",
        ),
        sa.UniqueConstraint(
            "authority_id", "financial_year", "kind", name=op.f("uq_finance_alert_authority_id_financial_year_kind")
        ),
        sa.CheckConstraint(_in("kind", kinds), name="kind"),
        _financial_year_check(),
        sa.CheckConstraint(
            f"(kind = {used}) = (budget_allocation IS NOT NULL)"
            " AND (budget_allocation IS NULL) = (percentage_used IS NULL)",
            name="budget_presence",
        ),
        sa.CheckConstraint("spend >= 0", name="spend_non_negative"),
    )
    op.create_table(
        "finance_notification",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("alert_id", sa.Uuid(), sa.ForeignKey("finance_alert.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("recipient", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.UniqueConstraint("alert_id", "recipient", name=op.f("uq_finance_notification_alert_id_recipient")),
        sa.CheckConstraint(_in("recipient", [r.value for r in FinanceAlertRecipient]), name="recipient"),
        sa.CheckConstraint("delivered_at IS NULL OR delivered_at >= created_at", name="delivered_after_created"),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
    )
    op.create_index(
        op.f("ix_finance_notification_undelivered"),
        "finance_notification",
        ["created_at"],
        postgresql_where=sa.text("delivered_at IS NULL"),
    )


def upgrade() -> None:
    _add_financial_year_start_month()
    _create_budget_allocation()
    _create_spend()
    _create_alerts()


def downgrade() -> None:
    op.drop_table("finance_notification")
    op.drop_table("finance_alert")
    op.drop_table("spend_line")
    op.drop_table("finance_work_order")
    op.drop_table("budget_allocation_unit")
    op.drop_table("budget_allocation")
    op.execute("DROP TRIGGER IF EXISTS authority_financial_year_default ON authority")
    op.execute("DROP FUNCTION IF EXISTS authority_financial_year_default()")
    op.drop_constraint(op.f("ck_authority_financial_year_start_month"), "authority", type_="check")
    op.drop_column("authority", "financial_year_start_month")
