"""Dedup_Service: the linked-Report count of each Incident.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13

Requirement 5.4: for every Incident the count of linked Reports equals the number of Reports
merged into it. This revision adds ``incident.linked_report_count`` and keeps it equal to the
number of ``report`` rows whose ``incident_id`` is the Incident:

* the ``report_linked_count`` trigger adjusts the count of the old and new Incident whenever a
  Report is inserted with an Incident, re-linked (Dedup merge, Triage_Officer merge) or
  deleted, in the same transaction as the change, so no writer can let the two drift apart;
* existing Incidents are back-filled from their linked Reports.

The count is never set directly by services. ``ck_incident_linked_report_count_non_negative``
guards against a broken trigger.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_COUNT_FUNCTION = """
CREATE FUNCTION report_linked_count() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') AND OLD.incident_id IS NOT NULL
       AND (TG_OP = 'DELETE' OR NEW.incident_id IS DISTINCT FROM OLD.incident_id) THEN
        UPDATE incident SET linked_report_count = linked_report_count - 1 WHERE id = OLD.incident_id;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') AND NEW.incident_id IS NOT NULL
       AND (TG_OP = 'INSERT' OR NEW.incident_id IS DISTINCT FROM OLD.incident_id) THEN
        UPDATE incident SET linked_report_count = linked_report_count + 1 WHERE id = NEW.incident_id;
    END IF;
    RETURN NULL;
END
$$
"""


def upgrade() -> None:
    op.add_column(
        "incident",
        sa.Column(
            "linked_report_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
            comment="Reports linked to the Incident; maintained by the report_linked_count trigger (5.4)",
        ),
    )
    op.create_check_constraint(
        op.f("ck_incident_linked_report_count_non_negative"), "incident", "linked_report_count >= 0"
    )
    op.execute(
        "UPDATE incident i SET linked_report_count = r.n"
        " FROM (SELECT incident_id, count(*) AS n FROM report WHERE incident_id IS NOT NULL GROUP BY incident_id) r"
        " WHERE r.incident_id = i.id"
    )
    op.execute(_COUNT_FUNCTION)
    op.execute(
        "CREATE TRIGGER report_linked_count AFTER INSERT OR UPDATE OF incident_id OR DELETE ON report"
        " FOR EACH ROW EXECUTE FUNCTION report_linked_count()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS report_linked_count ON report")
    op.execute("DROP FUNCTION IF EXISTS report_linked_count()")
    op.drop_constraint(op.f("ck_incident_linked_report_count_non_negative"), "incident", type_="check")
    op.drop_column("incident", "linked_report_count")
